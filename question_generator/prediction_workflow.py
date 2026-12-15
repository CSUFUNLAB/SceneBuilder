from __future__ import annotations

import csv
from collections import defaultdict
from collections.abc import Set
from dataclasses import dataclass
from copy import deepcopy
import json
import math
from pathlib import Path
import random
import re
import shutil
import time
from typing import Any, Callable

from .config import CategoryConfig, QuestionGeneratorConfig, load_config
from .evidence import SATURATION_THRESHOLD, _complete_flow_path, channel_directional_throughputs, infer_entity_state
from .models import (
    PredictionEventType,
    GeneratedQuestion,
    GenerationCount,
    QuestionTemplate,
)
from .runner import (
    CategoryRunResult,
    QuestionGenerationResult,
    _target_counts,
    ensure_question_outputs_absent,
)
from .scene import EntityRecord, SceneData
from .templates import load_template_bundle


DERIVATION_KIND = "prediction"
ORIGINAL_SCENES_DIR_NAME = "origin"
PREDICTION_SCENES_DIR_NAME = "predict"
SCENES_DIR_NAME = "scenes"
INPUT_DIR_NAME = "input"
THROUGHPUT_UNCHANGED_RELATIVE_TOLERANCE = 0.03
NEAR_SATURATION_RATIO = 0.80
FAULT_PREFERENCES = ("normal_to_saturated", "normal_to_congested")
CHANNEL_RELIEF = "saturated_to_normal"
SCENE_NAME_PATTERN = re.compile(
    r"^(?P<prefix>.+)_id(?P<scene_id>[0-9]+)_(?P<suffix>.+)$"
)
SCENE_INPUT_FILES = (
    "nodes.csv",
    "channels.csv",
    "interfaces.csv",
    "routing_matrix.csv",
    "traffic.jsonl",
    "metadata.json",
)


@dataclass(frozen=True)
class PredictionQuestionRule:
    event_type_id: str
    target_entity_type: str
    comparison_kind: str
    metric_name: str | None = None


_QUESTION_RULES = {
    "TP0001": PredictionQuestionRule("node_failure", "data_flow", "numeric", "throughput_mbps"),
    "TP0002": PredictionQuestionRule("node_failure", "channel", "state_prediction"),
    "TP0003": PredictionQuestionRule("node_failure", "data_flow", "state_prediction"),
    "TP0004": PredictionQuestionRule("channel_failure", "data_flow", "numeric", "throughput_mbps"),
    "TP0005": PredictionQuestionRule("channel_failure", "channel", "state_prediction"),
    "TP0006": PredictionQuestionRule("channel_failure", "data_flow", "state_prediction"),
    "TP0007": PredictionQuestionRule("flow_load_change", "data_flow", "numeric", "throughput_mbps"),
    "TP0008": PredictionQuestionRule("flow_load_change", "channel", "state_prediction"),
    "TP0009": PredictionQuestionRule("flow_load_change", "data_flow", "state_prediction"),
}


_ENTITY_STATE_VALUES = {
    "channel": ("normal", "saturated"),
    "data_flow": ("normal", "congested", "failed"),
}


def _state_transition_answers(rule: PredictionQuestionRule) -> tuple[str, ...]:
    if rule.target_entity_type != "data_flow":
        return ("normal_to_saturated", "saturated_to_normal", "unchanged")
    if rule.event_type_id == "flow_load_change":
        return ("normal_to_congested", "congested_to_normal", "unchanged")
    return (
        "normal_to_congested", "normal_to_failed",
        "congested_to_normal", "congested_to_failed", "unchanged",
    )


@dataclass(frozen=True)
class PredictionSourceScene:
    scene_dir: Path
    twin_file: Path
    nodes: tuple[dict[str, str], ...]
    channels: tuple[dict[str, str], ...]
    traffic: tuple[dict[str, Any], ...]
    routing_matrix: tuple[tuple[int, ...], ...]
    has_physical_faults: bool
    saturated_flow_ids: tuple[str, ...]
    normal_flow_ids: tuple[str, ...]


@dataclass(frozen=True)
class PredictionPlan:
    event_scenario_id: str
    event_type: str
    original_scene_id: str
    predicted_scene_id: str
    original_scene_file: Path
    predicted_scene_file: Path
    predicted_input_dir: Path
    event: dict[str, Any]

    @property
    def predicted_scene_dir(self) -> Path:
        return self.predicted_input_dir


@dataclass(frozen=True)
class PredictionPreparation:
    config: QuestionGeneratorConfig
    category: CategoryConfig
    scenes_root: Path
    source_scene_count: int
    plans: tuple[PredictionPlan, ...]


def prepare_prediction_scenes(
    config_path: str | Path,
    *,
    scenes_root: str | Path | None = None,
    progress: Callable[[str], None] | None = None,
) -> PredictionPreparation:
    started_at = time.monotonic()
    last_report_at = started_at

    def report(message: str, *, force: bool = True) -> None:
        nonlocal last_report_at
        if progress is None:
            return
        now = time.monotonic()
        if force or now - last_report_at >= 5.0:
            progress(
                f"[prediction prepare] {message} | elapsed={now - started_at:.1f}s"
            )
            last_report_at = now

    report("Loading configuration and question templates")
    config = load_config(config_path, scenes_root=scenes_root)
    category = config.categories["prediction"]
    template_bundle = load_template_bundle(
        category.template_file,
        "prediction",
    )
    _validate_templates(
        list(template_bundle.templates),
        template_bundle.event_types,
    )
    root = config.scenes_root
    if not root.is_dir():
        raise ValueError(f"scenes_root is not a directory: {root}")
    _ensure_prediction_outputs_absent(root, category)

    original_input_root = (
        root / ORIGINAL_SCENES_DIR_NAME / INPUT_DIR_NAME
    )
    original_scenes_root = (
        root / ORIGINAL_SCENES_DIR_NAME / SCENES_DIR_NAME
    )
    prediction_input_root = (
        root / PREDICTION_SCENES_DIR_NAME / INPUT_DIR_NAME
    )
    prediction_scenes_root = (
        root / PREDICTION_SCENES_DIR_NAME / SCENES_DIR_NAME
    )
    report(f"Scanning origin scenes: {original_input_root}")
    metadata_files = sorted(original_input_root.glob("*/metadata.json"))
    source_directories: list[Path] = []
    for index, metadata_file in enumerate(metadata_files, start=1):
        path = metadata_file.parent
        report(
            f"Scanning origin scenes: {index}/{len(metadata_files)} | {path.name}",
            force=False,
        )
        if (
            not _is_prediction_scene(path)
            and (original_scenes_root / f"{path.name}.jsonl").is_file()
            and (path / "labels.jsonl").is_file()
        ):
            source_directories.append(path)
    report(
        f"Origin scenes scanned: {len(metadata_files)} | "
        f"complete={len(source_directories)} | "
        f"skipped={len(metadata_files) - len(source_directories)}"
    )
    eligible_sources: list[PredictionSourceScene] = []
    options = _prediction_options(category)
    scenes_per_event = int(options["scenes_per_event"])
    saturated_count = round(scenes_per_event * float(options["load_change_saturated_flow_ratio"]))
    relief_count = 0
    for template in template_bundle.templates:
        if template.template_id == "TP0008":
            quotas = dict(_target_counts(template, category.questions_per_template))
            relief_count = min(saturated_count, quotas.get(CHANNEL_RELIEF, 0))
    relief_candidates: list[tuple[int, float, PredictionSourceScene, dict[str, Any]]] = []
    fault_pools = {
        spec.entity_type: {preference: {} for preference in FAULT_PREFERENCES}
        for spec in template_bundle.event_types if spec.entity_type in {"node", "channel"}
    }
    report(f"Loading source scenes: 0/{len(source_directories)}")
    for index, path in enumerate(source_directories, start=1):
        report(
            f"Loading source scenes: {index - 1}/{len(source_directories)} complete | "
            f"reading {path.name}",
            force=index == 1,
        )
        twin = SceneData.from_jsonl(original_scenes_root / f"{path.name}.jsonl")
        source = _load_source_scene(path, twin)
        if source.has_physical_faults:
            continue
        eligible_sources.append(source)
        if relief_count and source.saturated_flow_ids:
            events = _channel_relief_events(twin, source, options["load_change_multiplier_range"])
            for rank, (share, event) in enumerate(events):
                relief_candidates.append((rank, share, source, event))
        for entity_type, pools in fault_pools.items():
            rows = source.nodes if entity_type == "node" else source.channels
            normal_ids = {row[f"{entity_type}_id"] for row in rows if row.get("state", "normal") == "normal"}
            for preference, pool in pools.items():
                locations = _preferred_fault_locations(twin, entity_type, preference) & normal_ids
                for entity_id in sorted(locations):
                    pool[(path, entity_id)] = source
    report(f"Loaded {len(source_directories)} source scenes | eligible={len(eligible_sources)}")
    if not source_directories:
        raise ValueError(
            "Prediction generation requires at least one origin scene with "
            "complete twin.jsonl and labels.jsonl outputs; run "
            "'python main.py twin -t origin' first"
        )
    prediction_input_root.mkdir(parents=True, exist_ok=True)
    prediction_scenes_root.mkdir(parents=True, exist_ok=True)

    rng = random.Random(config.seed)
    plans: list[PredictionPlan] = []
    report(
        f"Preparing derived inputs: {len(template_bundle.event_types)} change types "
        f"x up to {scenes_per_event} scenes | allocating scene IDs"
    )
    next_scene_numeric_id, scene_id_width = _next_scene_id(root)
    serial = 0
    for spec in template_bundle.event_types:
        event_type = spec.event_type_id
        used_changes: dict[Path, set[tuple[str, float | None]]] = defaultdict(set)
        event_plan_start = len(plans)
        report(f"Preparing {event_type}: 0/{scenes_per_event}")
        pools = fault_pools.get(spec.entity_type, {})
        for preference, pool in pools.items():
            report(f"{event_type} {preference}: {len(pool)} candidate origin/location pairs")
        flow_classes: list[str | None] = [None] * scenes_per_event
        targeted_loads = []
        if (
            spec.entity_type == "data_flow"
            and spec.change == "load_change"
        ):
            rng.shuffle(relief_candidates)
            # Try each origin's strongest contributor before its other candidates.
            relief_candidates.sort(key=lambda candidate: (candidate[0], -candidate[1]))
            targeted_loads = relief_candidates[:relief_count]
            report(f"Preparing {len(targeted_loads)}/{relief_count} targeted {CHANNEL_RELIEF} load changes")
            flow_classes = [
                *("saturated" for _ in range(saturated_count - len(targeted_loads))),
                *(
                    "normal"
                    for _ in range(scenes_per_event - saturated_count)
                ),
            ]
            rng.shuffle(flow_classes)
            flow_classes = [CHANNEL_RELIEF] * len(targeted_loads) + flow_classes
        for flow_class in flow_classes:
            report(
                f"Preparing {event_type}: {len(plans) - event_plan_start}/{scenes_per_event} "
                f"| selecting source"
                + (f" ({flow_class})" if flow_class is not None else ""),
                force=False,
            )
            available = [preference for preference, pool in pools.items() if pool]
            if flow_class == CHANNEL_RELIEF:
                _, _, source, event = targeted_loads.pop()
                selected = source, event
            elif available:
                preference = rng.choice(available)
                pool = pools[preference]
                location = min(pool, key=lambda pair: len(used_changes[pair[0]]))
                source = pool[location]
                for other_pool in pools.values():
                    other_pool.pop(location, None)
                selected = source, _fault_event(spec.entity_type, location[1], preference)
            else:
                candidates = eligible_sources.copy()
                rng.shuffle(candidates)
                candidates.sort(key=lambda src: len(used_changes[src.scene_dir]))
                selected = None
                for source in candidates:
                    event = _select_event(
                        source, spec, rng, options, flow_class=flow_class,
                        used_changes=used_changes[source.scene_dir],
                    )
                    if event is not None:
                        selected = source, event
                        break
            if selected is None:
                report(
                    f"No eligible source remains for {event_type}"
                    + (f" ({flow_class})" if flow_class is not None else "")
                    + f" | prepared={len(plans) - event_plan_start}/{scenes_per_event}"
                )
                if flow_class is not None:
                    continue
                break
            source, event = selected
            used_changes[source.scene_dir].add((event["entity_id"], event.get("after_demand_mbps")))
            serial += 1
            event_scenario_id = f"E{serial:08d}"
            predicted_scene_numeric_id = next_scene_numeric_id
            next_scene_numeric_id += 1
            predicted_scene_id = _predicted_scene_name(
                source.scene_dir.name,
                predicted_scene_numeric_id,
                scene_id_width,
                event_scenario_id,
            )
            predicted_scene_dir = prediction_input_root / predicted_scene_id
            if predicted_scene_dir.exists():
                raise ValueError(
                    f"Refusing to overwrite unrecognized scene directory: {predicted_scene_dir}"
                )
            report(
                f"Preparing {event_type}: {len(plans) - event_plan_start}/{scenes_per_event} complete "
                f"| writing {predicted_scene_id}",
                force=False,
            )
            try:
                _create_predicted_scene(
                    source,
                    predicted_scene_dir,
                    predicted_scene_id,
                    predicted_scene_numeric_id,
                    event_scenario_id,
                    event_type,
                    event,
                )
            except Exception:
                if predicted_scene_dir.is_dir():
                    shutil.rmtree(predicted_scene_dir)
                raise
            plans.append(
                PredictionPlan(
                    event_scenario_id=event_scenario_id,
                    event_type=event_type,
                    original_scene_id=source.scene_dir.name,
                    predicted_scene_id=predicted_scene_id,
                    original_scene_file=source.twin_file,
                    predicted_scene_file=(
                        prediction_scenes_root
                        / f"{predicted_scene_id}.jsonl"
                    ),
                    predicted_input_dir=predicted_scene_dir,
                    event=event,
                )
            )
        report(
            f"Prepared {event_type}: {len(plans) - event_plan_start}/{scenes_per_event} "
            f"| total={len(plans)}"
        )

    report(f"Preparation complete: {len(plans)} scene(s)")
    return PredictionPreparation(
        config=config,
        category=category,
        scenes_root=root,
        source_scene_count=len(source_directories),
        plans=tuple(plans),
    )


def generate_prediction_questions(
    config_path: str | Path,
    *,
    scenes_root: str | Path | None = None,
    progress: Callable[[str], None] | None = None,
) -> QuestionGenerationResult:
    config = load_config(config_path, scenes_root=scenes_root)
    category = config.categories["prediction"]
    root = config.scenes_root
    ensure_question_outputs_absent(category)
    template_bundle = load_template_bundle(
        category.template_file,
        "prediction",
    )
    templates = list(template_bundle.templates)
    _validate_templates(templates, template_bundle.event_types)
    plans = _load_prediction_plans(
        root, template_bundle.event_types, progress=progress
    )
    if not plans:
        raise ValueError(
            "No completed prediction scene pairs are available; run "
            "'python main.py twin -t prediction' first"
        )
    questions: list[GeneratedQuestion] = []
    generated_by_target: dict[tuple[str, str], int] = {}
    rng = random.Random(config.seed)
    original_scene_cache: dict[Path, SceneData] = {}
    predicted_scene_cache: dict[Path, SceneData] = {}
    prediction_options = _prediction_options(category)
    related_probability = float(
        prediction_options["related_target_probability"]
    )
    question_number = 1
    event_type_by_id = {
        event_type.event_type_id: event_type
        for event_type in template_bundle.event_types
    }
    for template in templates:
        rule = _question_rule(template)
        event_type = event_type_by_id[rule.event_type_id]
        matching_plans = [
            plan
            for plan in plans
            if plan.event_type == rule.event_type_id
        ]
        for target_label, requested in _target_counts(
            template,
            category.questions_per_template,
        ):
            shuffled_plans = list(matching_plans)
            rng.shuffle(shuffled_plans)
            selected_candidates: list[
                tuple[
                    PredictionPlan,
                    dict[str, str],
                    bool,
                    str,
                    dict[str, Any] | None,
                ]
            ] = []
            remaining_related_candidates = []
            remaining_other_candidates = []
            for plan in shuffled_plans:
                try:
                    before = original_scene_cache.get(plan.original_scene_file)
                    if before is None:
                        before = SceneData.from_jsonl(plan.original_scene_file)
                        original_scene_cache[plan.original_scene_file] = before
                    after = predicted_scene_cache.get(plan.predicted_scene_file)
                    if after is None:
                        after = SceneData.from_jsonl(plan.predicted_scene_file)
                        predicted_scene_cache[plan.predicted_scene_file] = after
                    scene_candidates = _find_evidence_candidates(
                        before,
                        after,
                        template,
                        rule,
                        event_type,
                        plan.event,
                        target_label,
                    )
                except (OSError, ValueError):
                    continue

                related_candidates = [
                    candidate
                    for candidate in scene_candidates
                    if candidate[1]
                ]
                other_candidates = [
                    candidate
                    for candidate in scene_candidates
                    if not candidate[1]
                ]
                prefer_related = rng.random() < related_probability
                preferred = (
                    related_candidates
                    if prefer_related
                    else other_candidates
                )
                fallback = (
                    other_candidates
                    if prefer_related
                    else related_candidates
                )
                available = preferred or fallback
                if not available:
                    continue
                replacements, related, answer_label, evidence = available.pop(
                    rng.randrange(len(available))
                )
                selected_candidates.append(
                    (plan, replacements, related, answer_label, evidence)
                )
                if len(selected_candidates) == requested:
                    break
                remaining_related_candidates.extend(
                    (plan, *candidate) for candidate in related_candidates
                )
                remaining_other_candidates.extend(
                    (plan, *candidate) for candidate in other_candidates
                )

            # Cover different scenes first, then fill the quota with other
            # targets from those scenes. Pop each candidate to avoid duplicates.
            while len(selected_candidates) < requested and (
                remaining_related_candidates or remaining_other_candidates
            ):
                if rng.random() < related_probability:
                    remaining_pool = remaining_related_candidates or remaining_other_candidates
                else:
                    remaining_pool = remaining_other_candidates or remaining_related_candidates
                selected_candidates.append(
                    remaining_pool.pop(rng.randrange(len(remaining_pool)))
                )

            for (
                plan,
                replacements,
                _,
                answer_label,
                evidence,
            ) in selected_candidates:
                question = GeneratedQuestion(
                    question_id=f"Q{question_number:08d}",
                    question_type="prediction",
                    template_id=template.template_id,
                    question=template.render(replacements),
                    label=answer_label,
                    scene_name=plan.predicted_scene_id,
                    original_scene_id=plan.original_scene_id,
                    predicted_scene_id=plan.predicted_scene_id,
                    evidence=evidence,
                )
                question_number += 1
                questions.append(question)
            generated_by_target[(template.template_id, target_label)] = len(
                selected_candidates
            )

    _write_questions(category.output_file, questions)
    counts = tuple(
        GenerationCount(
            template_id=template.template_id,
            target_label=target_label,
            requested=requested,
            generated=generated_by_target.get(
                (template.template_id, target_label),
                0,
            ),
        )
        for template in templates
        for target_label, requested in _target_counts(
            template,
            category.questions_per_template,
        )
    )
    category_result = CategoryRunResult(
        category="prediction",
        output_file=category.output_file,
        scene_output_files=(),
        generated_count=len(questions),
        counts=counts,
    )
    return QuestionGenerationResult(
        scene_count=len(plans),
        categories=(category_result,),
    )


def _validate_templates(
    templates: list[QuestionTemplate],
    event_types: tuple[PredictionEventType, ...],
) -> None:
    event_type_by_id = {
        event_type.event_type_id: event_type
        for event_type in event_types
    }
    for template in templates:
        rule = _question_rule(template)
        event_type = event_type_by_id.get(rule.event_type_id)
        if event_type is None:
            raise ValueError(
                f"{template.template_id} references unknown event rule "
                f"{rule.event_type_id}"
            )
        expected_placeholders = template_placeholder_names(
            template,
            rule,
            event_type,
        )
        if set(template.placeholders) != expected_placeholders:
            raise ValueError(
                f"{template.template_id} placeholders must be "
                f"{sorted(expected_placeholders)}, got {list(template.placeholders)}"
            )
        expected_answers = (
            ("increase", "unchanged", "decrease")
            if rule.comparison_kind == "numeric"
            else _state_transition_answers(rule)
        )
        if template.answer_values != expected_answers:
            raise ValueError(
                f"{template.template_id} answers must be {list(expected_answers)}"
            )


def _question_rule(template: QuestionTemplate) -> PredictionQuestionRule:
    try:
        return _QUESTION_RULES[template.template_id]
    except KeyError as exc:
        raise ValueError(
            f"No prediction generation rule for {template.template_id}"
        ) from exc


def _prediction_options(category: CategoryConfig) -> dict[str, object]:
    options: dict[str, object] = {
        "load_change_multiplier_range": (0.0, 3.0),
        "load_change_saturated_flow_ratio": 0.5,
        "related_target_probability": 0.8,
        "scenes_per_event": 3,
    }
    options.update(category.options)
    raw_range = options["load_change_multiplier_range"]
    if (
        not isinstance(raw_range, (list, tuple))
        or len(raw_range) != 2
        or any(isinstance(value, bool) for value in raw_range)
    ):
        raise ValueError(
            "prediction options.load_change_multiplier_range must contain two numbers"
        )
    lower, upper = (_finite_number(value) for value in raw_range)
    if lower is None or upper is None or not 0 <= lower <= upper or lower == upper == 1:
        raise ValueError(
            "prediction options.load_change_multiplier_range must allow "
            "a non-negative demand change"
        )
    options["load_change_multiplier_range"] = (lower, upper)
    for name in ("related_target_probability", "load_change_saturated_flow_ratio"):
        probability = _finite_number(options[name])
        if probability is None or not 0 <= probability <= 1:
            raise ValueError(f"prediction options.{name} must be in [0, 1]")
        options[name] = probability
    scenes_per_event = options["scenes_per_event"]
    if (
        isinstance(scenes_per_event, bool)
        or not isinstance(scenes_per_event, int)
        or scenes_per_event <= 0
    ):
        raise ValueError("prediction options.scenes_per_event must be a positive integer")
    return options


def _channel_relief_events(
    scene: SceneData, source: PredictionSourceScene, multiplier_range: tuple[float, float],
) -> list[tuple[float, dict[str, Any]]]:
    lower, upper = multiplier_range
    if lower >= 1:
        return []
    demands = {row["flow_id"]: float(row["demand_mbps"]) for row in source.traffic}
    candidates = {}
    for channel in scene.entities("channel"):
        if channel.label != "saturated" or infer_entity_state(scene, channel) != "saturated":
            continue
        rates = channel_directional_throughputs(scene, channel)
        capacity = float(channel.properties["original_capacity_mbps"])
        threshold = capacity * SATURATION_THRESHOLD
        if rates is None or min(rates) >= threshold:
            continue
        direction = scene.channel_endpoint_nodes(channel)
        if rates[1] > rates[0]:
            direction = direction[::-1]
        contributions = {}
        for carried in channel.relations["carries"]:
            flow_id = carried["data_flow_id"]
            flow = scene.entity("data_flow", flow_id)
            if flow is not None and scene.flow_direction_on_channel(flow, channel) == direction:
                contributions[flow_id] = float(carried["bandwidth_mbps"])
        # Other flows can take freed bandwidth up to their offered demand.
        offered_load = sum(max(demands.get(fid, 0.0), rate) for fid, rate in contributions.items())
        excess = max(rates) - threshold
        for flow_id, bandwidth in contributions.items():
            demand = demands.get(flow_id, 0.0)
            if demand <= 0 or bandwidth <= excess:
                continue
            before_state = _evidence_backed_entity_state(scene, "data_flow", flow_id)
            if before_state is None:
                continue
            offered = max(demand, bandwidth)
            ceiling = (threshold - (offered_load - offered)) / offered
            if lower >= ceiling:
                continue
            multiplier = (lower + min(upper, ceiling)) / 2
            new_demand = round(demand * multiplier, 6)
            if new_demand >= demand or new_demand >= demand * ceiling:
                continue
            key = (flow_id, new_demand)
            share = bandwidth / capacity
            if key not in candidates or share > candidates[key][0]:
                candidates[key] = share, {
                    "entity_type": "data_flow", "entity_id": flow_id, "input_entity_id": flow_id,
                    "before_state": before_state, "multiplier": multiplier, "after_demand_mbps": new_demand,
                    "source_flow_class": "saturated", "sampling_preference": CHANNEL_RELIEF,
                    "preferred_channel_id": channel.entity_id,
                }
    return sorted(candidates.values(), key=lambda item: item[0], reverse=True)


def _fault_event(entity_type: str, entity_id: str, preference: str | None = None) -> dict[str, Any]:
    return {
        "entity_type": entity_type,
        "entity_id": entity_id,
        "input_entity_id": entity_id,
        "before_state": "normal",
        "sampling_preference": preference,
        "used_preference": preference is not None,
    }


def _select_event(
    source: PredictionSourceScene,
    spec: PredictionEventType,
    rng: random.Random,
    options: dict[str, object],
    *,
    flow_class: str | None = None,
    used_changes: Set[tuple[str, float | None]] = frozenset(),
) -> dict[str, Any] | None:
    if source.has_physical_faults:
        return None
    if spec.entity_type in {"node", "channel"}:
        rows = source.nodes if spec.entity_type == "node" else source.channels
        ids = [
            str(row[f"{spec.entity_type}_id"]) for row in rows
            if row.get("state", "normal") == "normal"
            and (str(row[f"{spec.entity_type}_id"]), None) not in used_changes
        ]
        if not ids:
            return None
        return _fault_event(spec.entity_type, rng.choice(ids))

    allowed_ids = (
        set(source.saturated_flow_ids) if flow_class == "saturated"
        else set(source.normal_flow_ids) if flow_class == "normal"
        else None
    )
    flows = [
        row for row in source.traffic
        if float(row.get("demand_mbps", 0)) > 0
        and (allowed_ids is None or str(row["flow_id"]) in allowed_ids)
    ]
    lower, upper = options["load_change_multiplier_range"]
    rng.shuffle(flows)
    for flow in flows:
        flow_id = str(flow["flow_id"])
        demand = float(flow["demand_mbps"])
        multiplier = rng.uniform(float(lower), float(upper))
        new_demand = round(demand * multiplier, 6)
        if not _demand_changed(demand, new_demand) or (flow_id, new_demand) in used_changes:
            continue
        event = {
            "entity_type": "data_flow",
            "entity_id": flow_id,
            "input_entity_id": flow_id,
            "before_state": "normal",
            "multiplier": multiplier,
            "after_demand_mbps": new_demand,
        }
        if flow_class is not None:
            event["source_flow_class"] = flow_class
        return event
    return None


def _change_placeholder(
    rule: PredictionQuestionRule,
    event_type: PredictionEventType,
) -> str:
    name = _entity_placeholder(event_type.entity_type)
    # Two objects of the same type need separate slots, even when their IDs match.
    return f"changed_{name}" if event_type.entity_type == rule.target_entity_type else name


def template_placeholder_names(
    template: QuestionTemplate,
    rule: PredictionQuestionRule,
    event_type: PredictionEventType,
) -> set[str]:
    names = {
        _change_placeholder(rule, event_type),
        _entity_placeholder(rule.target_entity_type),
    }
    if event_type.entity_type == "data_flow":
        names.add("demand_mbps")
    return names


def _preferred_fault_locations(scene: SceneData, entity_type: str, preference: str) -> set[str]:
    """Cut a competing flow upstream while preserving traffic to a busy downstream outlet."""
    upstream = set()
    downstream = set()
    for interface in scene.entities("interface"):
        nodes = interface.relations["node"]
        channels = interface.relations["channel"]
        if len(nodes) != 1 or len(channels) != 1:
            continue
        hop = (nodes[0], channels[0])
        props = interface.properties
        if interface.label == "saturated" or (_finite_number(props.get("tx_drop_packets")) or 0) > 0:
            upstream.add(hop)
        if preference == "normal_to_congested":
            if (_finite_number(props.get("queue_current_packets")) or 0) > 0:
                downstream.add(hop)
        else:
            channel = scene.entity("channel", channels[0])
            if channel is None or channel.label != "normal":
                continue
            capacity = _finite_number(channel.properties.get("original_capacity_mbps"))
            rate = _finite_number(props.get("tx_rate_mbps"))
            if capacity is None or capacity <= 0 or rate is None:
                continue
            if NEAR_SATURATION_RATIO <= rate / capacity < SATURATION_THRESHOLD:
                downstream.add(hop)
    if not upstream or not downstream:
        return set()

    hops = {}
    routes = {}
    positions = defaultdict(dict)
    normal_flows = set()
    for flow in scene.entities("data_flow"):
        path = _complete_flow_path(scene, flow)
        if path is None or flow.label not in {"normal", "congested"}:
            continue
        nodes, channels = path
        channel_ids = [channel.entity_id for channel in channels]
        flow_id = flow.entity_id
        routes[flow_id] = nodes if entity_type == "node" else channel_ids
        hops[flow_id] = list(zip(nodes, channel_ids))
        for index, hop in enumerate(hops[flow_id]):
            positions[hop][flow_id] = index
        if flow.label == "normal":
            normal_flows.add(flow_id)

    locations = set()
    for outlet in downstream:
        users = positions[outlet]
        for flow_id, outlet_index in users.items():
            protected = set(routes[flow_id])
            if preference == "normal_to_congested":
                targets = normal_flows.intersection(users) - {flow_id}
                if not targets:
                    continue
                # Leave at least one normal flow using this same outlet intact.
                protected.update(set.intersection(*(set(routes[target]) for target in targets)))
            for shared in upstream.intersection(hops[flow_id][:outlet_index]):
                for rival, index in positions[shared].items():
                    if rival not in users:
                        locations.update(set(routes[rival][:index]) - protected)
    return {
        entity_id for entity_id in locations
        if _evidence_backed_entity_state(scene, entity_type, entity_id) is not None
    }


def _flow_touches_entity(
    flow: EntityRecord,
    entity_type: str,
    entity_id: str,
) -> bool:
    if entity_type == "data_flow":
        return flow.entity_id == entity_id
    if entity_type == "node":
        return entity_id in {
            str(node_id)
            for node_id in flow.relations.get("path_nodes", [])
        }
    if entity_type == "channel":
        return entity_id in {
            str(channel_id)
            for channel_id in flow.relations.get("path_channels", [])
        }
    return False


def _entity_placeholder(entity_type: str) -> str:
    return {
        "node": "node_id",
        "channel": "channel_id",
        "data_flow": "data_flow_id",
    }[entity_type]


def _load_source_scene(
    scene_dir: Path,
    twin: SceneData,
) -> PredictionSourceScene:
    nodes, _ = _read_csv(scene_dir / "nodes.csv")
    channels, _ = _read_csv(scene_dir / "channels.csv")
    interfaces, _ = _read_csv(scene_dir / "interfaces.csv")
    traffic = _read_jsonl(scene_dir / "traffic.jsonl")
    routing_matrix = _read_routing_matrix(
        scene_dir / "routing_matrix.csv",
        len(nodes),
    )
    saturated_flow_ids: list[str] = []
    normal_flow_ids: list[str] = []
    for flow in twin.entities("data_flow"):
        path_channels = [
            twin.entity("channel", str(channel_id))
            for channel_id in flow.relations.get("path_channels", [])
        ]
        path_interfaces = [
            twin.entity("interface", str(interface_id))
            for channel in path_channels
            if channel is not None
            for interface_id in channel.relations.get("connects", [])
        ]
        is_saturated = any(
            entity is not None and entity.label == "saturated"
            for entity in (*path_channels, *path_interfaces)
        )
        if is_saturated:
            saturated_flow_ids.append(flow.entity_id)
        elif flow.label == "normal":
            normal_flow_ids.append(flow.entity_id)

    has_physical_faults = (
        any(row.get("state") == "disabled" for row in nodes)
        or any(row.get("state") in {"disabled", "degraded"} for row in channels)
        or any(row.get("state") == "disabled" for row in interfaces)
    )
    return PredictionSourceScene(
        scene_dir=scene_dir,
        twin_file=twin.source_file,
        nodes=tuple(nodes),
        channels=tuple(channels),
        traffic=tuple(traffic),
        routing_matrix=routing_matrix,
        has_physical_faults=has_physical_faults,
        saturated_flow_ids=tuple(saturated_flow_ids),
        normal_flow_ids=tuple(normal_flow_ids),
    )


def _create_predicted_scene(
    source: PredictionSourceScene,
    destination: Path,
    predicted_scene_id: str,
    predicted_scene_numeric_id: int,
    event_scenario_id: str,
    event_type: str,
    event: dict[str, Any],
) -> None:
    destination.mkdir(parents=True)
    for file_name in SCENE_INPUT_FILES:
        source_file = source.scene_dir / file_name
        if not source_file.is_file():
            raise ValueError(f"Original scene is missing {source_file}")
        shutil.copy2(source_file, destination / file_name)

    nodes, node_fields = _read_csv(destination / "nodes.csv")
    channels, channel_fields = _read_csv(destination / "channels.csv")
    interfaces, _ = _read_csv(destination / "interfaces.csv")
    traffic = _read_jsonl(destination / "traffic.jsonl")
    entity_type = str(event["entity_type"])
    raw_id = str(event["input_entity_id"])

    if entity_type == "node":
        row = _find_row(nodes, "node_id", raw_id)
        row["state"] = "disabled"
        event["after_state"] = row["state"]
    elif entity_type == "channel":
        row = _find_row(channels, "channel_id", raw_id)
        row["state"] = "disabled"
        row["capacity_multiplier"] = "1.0"
        event["after_state"] = row["state"]
    else:
        row = _find_row(traffic, "flow_id", raw_id)
        before_demand = float(row["demand_mbps"])
        after_demand = round(before_demand * float(event["multiplier"]), 6)
        if not _demand_changed(before_demand, after_demand):
            raise ValueError("flow_load_change must set a different non-negative flow demand")
        row["demand_mbps"] = after_demand
        event["before_demand_mbps"] = before_demand
        event["after_demand_mbps"] = after_demand

    _write_csv(destination / "nodes.csv", node_fields, nodes)
    _write_csv(destination / "channels.csv", channel_fields, channels)
    _write_jsonl(destination / "traffic.jsonl", traffic)
    _update_prediction_metadata(
        destination / "metadata.json",
        source.scene_dir.name,
        predicted_scene_id,
        predicted_scene_numeric_id,
        event_scenario_id,
        event_type,
        event,
        nodes,
        channels,
        interfaces,
        traffic,
    )


def _update_prediction_metadata(
    path: Path,
    original_scene_id: str,
    predicted_scene_id: str,
    predicted_scene_numeric_id: int,
    event_scenario_id: str,
    event_type: str,
    event: dict[str, Any],
    nodes: list[dict[str, str]],
    channels: list[dict[str, str]],
    interfaces: list[dict[str, str]],
    traffic: list[dict[str, Any]],
) -> None:
    with path.open("r", encoding="utf-8-sig") as handle:
        metadata = json.load(handle)
    metadata["scene_name"] = predicted_scene_id
    metadata["scene_id"] = predicted_scene_numeric_id
    metadata["derivation"] = {
        "kind": DERIVATION_KIND,
        "original_scene_id": original_scene_id,
        "predicted_scene_id": predicted_scene_id,
        "event_scenario_id": event_scenario_id,
        "event_type": event_type,
        "event": deepcopy(event),
    }
    physical_faults: list[dict[str, object]] = []
    physical_faults.extend(
        {
            "entity_type": "node",
            "entity_id": str(row["node_id"]),
            "state": "disabled",
        }
        for row in nodes
        if str(row.get("state", "normal")) == "disabled"
    )
    physical_faults.extend(
        {
            "entity_type": "channel",
            "entity_id": str(row["channel_id"]),
            "state": str(row.get("state", "normal")),
            **(
                {"capacity_multiplier": float(row.get("capacity_multiplier", 1.0))}
                if str(row.get("state", "normal")) == "degraded"
                else {}
            ),
        }
        for row in channels
        if str(row.get("state", "normal")) in {"disabled", "degraded"}
    )
    physical_faults.extend(
        {
            "entity_type": "interface",
            "entity_id": str(row["interface_id"]),
            "state": "disabled",
        }
        for row in interfaces
        if str(row.get("state", "normal")) == "disabled"
    )
    fault_generation = metadata.setdefault("generation", {}).setdefault(
        "fault_generation",
        {},
    )
    fault_generation["selected_scenario"] = (
        "normal" if not physical_faults else "single" if len(physical_faults) == 1 else "multiple"
    )
    fault_generation["fault_count"] = len(physical_faults)
    fault_generation["faulted_entities"] = physical_faults
    summary = metadata.setdefault("summary", {})
    summary["fault_scenario"] = fault_generation["selected_scenario"]
    summary["fault_count"] = len(physical_faults)
    summary["flow_count"] = len(traffic)
    _write_json(path, metadata)


def _find_evidence_candidates(
    before: SceneData,
    after: SceneData,
    template: QuestionTemplate,
    rule: PredictionQuestionRule,
    event_type: PredictionEventType,
    event: dict[str, Any],
    target_label: str,
) -> list[tuple[dict[str, str], bool, str, dict[str, Any] | None]]:
    event_entity_type = event_type.entity_type
    target_entity_type = rule.target_entity_type
    event_id = str(event["entity_id"])
    target_ids = [
        entity.entity_id
        for entity in before.entities(target_entity_type)
        if after.entity(target_entity_type, entity.entity_id) is not None
        and before.entity_is_in_flow_scope(target_entity_type, entity.entity_id)
        and not (
            rule.comparison_kind == "numeric"
            and event_entity_type == target_entity_type
            and entity.entity_id == event_id
        )
    ]
    if rule.comparison_kind == "state_prediction" and not _event_has_state_evidence(
        before, event_type, event
    ):
        return []

    candidates = []
    for target_id in target_ids:
        answer_label = _evaluate_target(before, after, rule, target_id)
        if answer_label is None or answer_label not in template.answer_values:
            continue
        if answer_label != target_label:
            continue
        replacements = {
            _change_placeholder(rule, event_type): event_id,
            _entity_placeholder(target_entity_type): target_id,
        }
        if event_entity_type == "data_flow":
            replacements["demand_mbps"] = str(event["after_demand_mbps"])
        candidates.append((
            replacements,
            _target_is_related_to_event(
                before, event_entity_type, target_entity_type, event_id, target_id
            ),
            answer_label,
            None,
        ))
    return candidates


def _evidence_backed_entity_state(
    scene: SceneData,
    entity_type: str,
    entity_id: str,
) -> str | None:
    entity = scene.entity(entity_type, entity_id)
    if entity is None or not entity.label:
        return None
    inferred_state = infer_entity_state(scene, entity)
    return inferred_state if inferred_state == entity.label else None


def _event_has_state_evidence(
    before: SceneData,
    event_type: PredictionEventType,
    event: dict[str, Any],
) -> bool:
    # The event is a stated physical intervention chosen from source inputs.
    # This check establishes the preceding state from public evidence. Traffic
    # silence alone cannot distinguish a node fault from failed interfaces.
    return (
        _evidence_backed_entity_state(
            before,
            event_type.entity_type,
            str(event.get("entity_id", "")),
        )
        is not None
    )


def _target_is_related_to_event(
    scene: SceneData,
    event_entity_type: str,
    target_entity_type: str,
    event_id: str,
    target_id: str,
) -> bool:
    if (
        event_entity_type == target_entity_type
        and event_id == target_id
    ):
        return True
    if event_entity_type == target_entity_type == "data_flow":
        changed_flow = scene.entity("data_flow", event_id)
        target_flow = scene.entity("data_flow", target_id)
        if changed_flow is None or target_flow is None:
            return False
        target_channels = {
            channel.entity_id for channel in scene.channels_on_flow_path(target_flow)
        }
        for channel in scene.channels_on_flow_path(changed_flow):
            if channel.entity_id not in target_channels:
                continue
            direction = scene.flow_direction_on_channel(changed_flow, channel)
            if direction is not None and direction == scene.flow_direction_on_channel(
                target_flow, channel
            ):
                return True
        return False
    return any(
        _flow_touches_entity(
            flow,
            event_entity_type,
            event_id,
        )
        and _flow_touches_entity(
            flow,
            target_entity_type,
            target_id,
        )
        for flow in scene.entities("data_flow")
    )


def _evaluate_target(
    before: SceneData,
    after: SceneData,
    rule: PredictionQuestionRule,
    target_id: str,
) -> str | None:
    target_entity_type = rule.target_entity_type
    before_entity = before.entity(target_entity_type, target_id)
    after_entity = after.entity(target_entity_type, target_id)
    if before_entity is None or after_entity is None:
        return None
    if rule.comparison_kind == "state_prediction":
        before_state = _evidence_backed_entity_state(before, target_entity_type, target_id)
        after_state = _evidence_backed_entity_state(after, target_entity_type, target_id)
        allowed = _ENTITY_STATE_VALUES[target_entity_type]
        if before_state not in allowed or after_state not in allowed:
            return None
        return "unchanged" if before_state == after_state else f"{before_state}_to_{after_state}"

    before_value = _finite_number(before_entity.properties.get("throughput_mbps"))
    after_value = _finite_number(after_entity.properties.get("throughput_mbps"))
    if before_value is None or after_value is None or min(before_value, after_value) < 0:
        return None
    return _numeric_transition(before_value, after_value)


def _numeric_transition(before: float, after: float) -> str:
    # The inclusive +/-3% band is relative to the original throughput.
    # At a zero baseline, only zero remains unchanged.
    difference = abs(after - before)
    tolerance = before * THROUGHPUT_UNCHANGED_RELATIVE_TOLERANCE
    if difference <= tolerance or (
        tolerance > 0 and math.isclose(difference, tolerance, rel_tol=1e-12, abs_tol=0.0)
    ):
        return "unchanged"
    return "increase" if after > before else "decrease"


def _demand_changed(before: float, after: float) -> bool:
    if not (math.isfinite(before) and math.isfinite(after) and before > 0 and after >= 0):
        return False
    return after != before


def _finite_number(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _read_csv(path: Path) -> tuple[list[dict[str, str]], list[str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None:
            raise ValueError(f"CSV file has no header: {path}")
        return [dict(row) for row in reader], list(reader.fieldnames)


def _read_routing_matrix(
    path: Path,
    node_count: int,
) -> tuple[tuple[int, ...], ...]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        raw_rows = [row for row in csv.reader(handle)]
    if len(raw_rows) != node_count or any(
        len(row) != node_count
        for row in raw_rows
    ):
        raise ValueError(
            f"{path} must be a square {node_count} x {node_count} matrix"
        )
    try:
        return tuple(
            tuple(int(value) for value in row)
            for row in raw_rows
        )
    except ValueError as exc:
        raise ValueError(f"{path} contains a non-integer value") from exc


def _write_csv(
    path: Path,
    field_names: list[str],
    rows: list[dict[str, object]],
) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    with temporary.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=field_names, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    temporary.replace(path)


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    values: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8-sig") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            value = json.loads(line)
            if not isinstance(value, dict):
                raise ValueError(f"{path}:{line_number} must contain a JSON object")
            values.append(value)
    return values


def _write_jsonl(path: Path, values: list[dict[str, object]]) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as handle:
        for value in values:
            handle.write(json.dumps(value, ensure_ascii=False, separators=(",", ":")))
            handle.write("\n")
    temporary.replace(path)


def _write_json(path: Path, value: dict[str, object]) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    temporary.replace(path)


def _write_questions(path: Path, questions: list[GeneratedQuestion]) -> None:
    if not questions:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_jsonl(path, [question.to_dict() for question in questions])


def _find_row(
    rows: list[dict[str, Any]],
    id_field: str,
    entity_id: str,
) -> dict[str, Any]:
    matches = [row for row in rows if str(row.get(id_field, "")) == entity_id]
    if len(matches) != 1:
        raise ValueError(f"Expected exactly one {id_field}={entity_id}")
    return matches[0]


def _is_prediction_scene(scene_dir: Path) -> bool:
    metadata_file = scene_dir / "metadata.json"
    if not metadata_file.is_file():
        return False
    try:
        with metadata_file.open("r", encoding="utf-8-sig") as handle:
            metadata = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return False
    return (
        isinstance(metadata, dict)
        and isinstance(metadata.get("derivation"), dict)
        and metadata["derivation"].get("kind") == DERIVATION_KIND
    )


def _load_prediction_plans(
    root: Path,
    event_types: tuple[PredictionEventType, ...],
    *,
    progress: Callable[[str], None] | None = None,
) -> list[PredictionPlan]:
    prediction_input_root = (
        root / PREDICTION_SCENES_DIR_NAME / INPUT_DIR_NAME
    )
    prediction_scenes_root = (
        root / PREDICTION_SCENES_DIR_NAME / SCENES_DIR_NAME
    )
    event_type_by_id = {
        event_type.event_type_id: event_type
        for event_type in event_types
    }
    plans: list[PredictionPlan] = []
    incomplete_count = 0
    for metadata_file in sorted(
        prediction_input_root.glob("*/metadata.json")
    ):
        with metadata_file.open("r", encoding="utf-8-sig") as handle:
            metadata = json.load(handle)
        derivation = metadata.get("derivation")
        if (
            not isinstance(derivation, dict)
            or derivation.get("kind") != DERIVATION_KIND
        ):
            continue
        event = derivation.get("event")
        if not isinstance(event, dict):
            continue
        original_scene_id = str(derivation.get("original_scene_id", ""))
        predicted_scene_id = str(
            derivation.get("predicted_scene_id", metadata_file.parent.name)
        )
        event_scenario_id = str(
            derivation.get("event_scenario_id", "")
        )
        event_type = str(derivation.get("event_type", ""))
        if (
            not original_scene_id
            or not predicted_scene_id
            or not event_scenario_id
            or event_type not in event_type_by_id
        ):
            continue
        event_spec = event_type_by_id[event_type]
        if (
            str(event.get("entity_type", ""))
            != event_spec.entity_type
            or predicted_scene_id != metadata_file.parent.name
        ):
            continue
        original_scene_file = (
            root / ORIGINAL_SCENES_DIR_NAME / SCENES_DIR_NAME
            / f"{original_scene_id}.jsonl"
        )
        predicted_scene_file = prediction_scenes_root / f"{predicted_scene_id}.jsonl"
        # Input-side labels are published only after successful Twin generation.
        # A Twin file alone may still be in progress or left by an interrupted run.
        required_outputs = (
            original_scene_file,
            root / ORIGINAL_SCENES_DIR_NAME / INPUT_DIR_NAME
            / original_scene_id / "labels.jsonl",
            predicted_scene_file,
            metadata_file.parent / "labels.jsonl",
        )
        if not all(path.is_file() for path in required_outputs):
            incomplete_count += 1
            continue
        if event_spec.entity_type == "data_flow":
            multiplier = _finite_number(event.get("multiplier"))
            before_demand = _finite_number(event.get("before_demand_mbps"))
            after_demand = _finite_number(event.get("after_demand_mbps"))
            demand_values_are_consistent = (
                multiplier is not None
                and before_demand is not None
                and after_demand is not None
                and math.isclose(
                    after_demand,
                    round(before_demand * multiplier, 6),
                    rel_tol=0.0,
                    abs_tol=1e-6,
                )
            )
            if (
                multiplier is None
                or multiplier < 0
                or before_demand is None
                or before_demand <= 0
                or after_demand is None
                or after_demand < 0
                or not demand_values_are_consistent
                or not _demand_changed(before_demand, after_demand)
            ):
                raise ValueError(
                    f"{metadata_file}: {event_type} requires a changed demand "
                    "and consistent before/after demand values; "
                    "clean and regenerate the prediction scenes"
                )
        plans.append(
            PredictionPlan(
                event_scenario_id=event_scenario_id,
                event_type=event_type,
                original_scene_id=original_scene_id,
                predicted_scene_id=predicted_scene_id,
                original_scene_file=original_scene_file,
                predicted_scene_file=predicted_scene_file,
                predicted_input_dir=metadata_file.parent,
                event=dict(event),
            )
        )
    if progress is not None:
        progress(
            f"Prediction scene pairs: using {len(plans)} complete pair(s); "
            f"skipping {incomplete_count} incomplete pair(s)."
        )
    return plans


def _ensure_prediction_outputs_absent(
    root: Path,
    category: CategoryConfig,
) -> None:
    prediction_input_root = (
        root / PREDICTION_SCENES_DIR_NAME / INPUT_DIR_NAME
    )
    prediction_scenes_root = (
        root / PREDICTION_SCENES_DIR_NAME / SCENES_DIR_NAME
    )
    candidates = [category.output_file]
    for output_root in (prediction_input_root, prediction_scenes_root):
        if output_root.is_dir():
            candidates.extend(output_root.iterdir())
        elif output_root.exists() or output_root.is_symlink():
            candidates.append(output_root)
    existing = next(
        (
            path
            for path in candidates
            if path.exists() or path.is_symlink()
        ),
        None,
    )
    if existing is not None:
        raise ValueError(
            f"Prediction output already exists: {existing}; run "
            "'python main.py clean -o twin -t prediction' first"
        )


def _next_scene_id(root: Path) -> tuple[int, int]:
    scene_ids: list[int] = []
    widths: list[int] = []
    for metadata_file in root.rglob("metadata.json"):
        scene_dir = metadata_file.parent
        match = SCENE_NAME_PATTERN.fullmatch(scene_dir.name)
        if match is None:
            continue
        token = match.group("scene_id")
        scene_ids.append(int(token))
        widths.append(len(token))
    return (max(scene_ids, default=0) + 1, max([4, *widths]))


def _predicted_scene_name(
    original_scene_name: str,
    scene_numeric_id: int,
    scene_id_width: int,
    event_scenario_id: str,
) -> str:
    match = SCENE_NAME_PATTERN.fullmatch(original_scene_name)
    if match is None:
        raise ValueError(
            "Original scene name does not follow '<prefix>_id<number>_<suffix>': "
            f"{original_scene_name}"
        )
    return (
        f"{match.group('prefix')}_"
        f"id{scene_numeric_id:0{scene_id_width}d}_"
        f"{match.group('suffix')}_"
        f"predict_{event_scenario_id}"
    )
