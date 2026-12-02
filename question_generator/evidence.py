from __future__ import annotations

import math

from .scene import EntityRecord, SceneData


SATURATION_THRESHOLD = 0.95
DEGRADATION_EVIDENCE_THRESHOLD = 0.60
MIN_OFFERED_PACKET_SAMPLE = 10
FLOAT_TOLERANCE = 1e-9


def _number(properties: dict[str, object], name: str) -> float | None:
    value = properties.get(name)
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def channel_directional_throughputs(
    scene: SceneData,
    channel: EntityRecord,
) -> tuple[float, float] | None:
    """Reconstruct both directional throughputs from carries and flow paths."""

    endpoint_nodes = scene.channel_endpoint_nodes(channel)
    if len(endpoint_nodes) != 2 or endpoint_nodes[0] == endpoint_nodes[1]:
        return None
    forward = (endpoint_nodes[0], endpoint_nodes[1])
    reverse = (endpoint_nodes[1], endpoint_nodes[0])
    totals = {forward: 0.0, reverse: 0.0}

    expected_directions: dict[str, tuple[str, str]] = {}
    for flow in scene.entities("data_flow"):
        path = _complete_flow_path(scene, flow)
        if path is None:
            return None
        path_nodes, path_channels = path
        matching_positions = [
            index
            for index, path_channel in enumerate(path_channels)
            if path_channel.entity_id == channel.entity_id
        ]
        if not matching_positions:
            continue
        if len(matching_positions) != 1:
            return None
        path_index = matching_positions[0]
        direction = (path_nodes[path_index], path_nodes[path_index + 1])
        if direction not in totals:
            return None
        expected_directions[flow.entity_id] = direction

    raw_carries = channel.relations.get("carries")
    if not isinstance(raw_carries, list):
        return None
    observed_flow_ids: set[str] = set()
    for item in raw_carries:
        if not isinstance(item, dict):
            return None
        flow_id = str(item.get("data_flow_id", ""))
        bandwidth = _number(item, "bandwidth_mbps")
        if (
            not flow_id
            or flow_id in observed_flow_ids
            or flow_id not in expected_directions
            or bandwidth is None
            or bandwidth < -FLOAT_TOLERANCE
        ):
            return None
        observed_flow_ids.add(flow_id)
        totals[expected_directions[flow_id]] += max(0.0, bandwidth)

    if observed_flow_ids != set(expected_directions):
        return None
    return totals[forward], totals[reverse]


def _maximum_channel_throughput(
    scene: SceneData,
    channel: EntityRecord,
) -> float | None:
    throughputs = channel_directional_throughputs(scene, channel)
    return max(throughputs) if throughputs is not None else None


def infer_flow_state(scene: SceneData, flow: EntityRecord) -> str | None:
    tx_packets = _number(flow.properties, "tx_packets")
    rx_packets = _number(flow.properties, "rx_packets")
    lost_packets = _number(flow.properties, "lost_packets")
    throughput = _number(flow.properties, "throughput_mbps")
    demand = _number(flow.properties, "demand_mbps")
    values = (tx_packets, rx_packets, lost_packets, throughput, demand)
    if any(value is None or value < 0 for value in values):
        return None
    if (
        demand <= 0
        or rx_packets + lost_packets > tx_packets
        or (rx_packets == 0 and throughput > FLOAT_TOLERANCE)
    ):
        return None
    if tx_packets <= 0:
        return None
    if rx_packets <= 0:
        return "failed"
    if lost_packets > 0:
        return "congested"

    path = _complete_flow_path(scene, flow)
    if path is None:
        return None
    path_nodes, channels = path
    congested = False
    for source, channel in zip(path_nodes, channels):
        senders = [
            interface
            for interface_id in channel.relations.get("connects", [])
            if (interface := scene.entity("interface", str(interface_id))) is not None
            and interface.relations["node"] == [source]
            and interface.relations["channel"] == [channel.entity_id]
        ]
        if len(senders) != 1:
            return None
        queue_size = _number(senders[0].properties, "queue_size_packets")
        queue_current = _number(senders[0].properties, "queue_current_packets")
        if (
            queue_size is None or queue_current is None
            or queue_size <= 0 or not 0 <= queue_current <= queue_size
        ):
            return None
        congested |= queue_current / queue_size >= SATURATION_THRESHOLD
    return "congested" if congested else "normal"


def _channel_directional_measurements(
    scene: SceneData,
    channel: EntityRecord,
) -> tuple[tuple[float, float], ...] | None:
    """Return sampled (offered, delivered) rates for both channel directions.

    A point-to-point channel exposes exactly two interfaces. For each direction, the
    sender interface's offered counters measure local IPv4 attempts, separately
    from actual device transmissions. The peer's receive counters measure delivery.
    This also covers a failed egress interface which cannot physically transmit.
    """

    connected = channel.relations.get("connects")
    if not isinstance(connected, list) or len(connected) != 2:
        return None
    interface_ids = [str(interface_id) for interface_id in connected]
    if not all(interface_ids) or interface_ids[0] == interface_ids[1]:
        return None

    interfaces = [scene.entity("interface", interface_id) for interface_id in interface_ids]
    if any(interface is None for interface in interfaces):
        return None
    if any(
        interface.relations.get("channel") != [channel.entity_id]
        for interface in interfaces
        if interface is not None
    ):
        return None

    measurements: list[tuple[float, float]] = []
    for sender, receiver in ((interfaces[0], interfaces[1]), (interfaces[1], interfaces[0])):
        if sender is None or receiver is None:
            continue
        offered = _number(sender.properties, "offered_rate_mbps")
        delivered = _number(receiver.properties, "rx_rate_mbps")
        offered_packets = _number(sender.properties, "offered_packets")
        if (
            offered is None
            or delivered is None
            or offered_packets is None
            or offered <= FLOAT_TOLERANCE
            or delivered < -FLOAT_TOLERANCE
            or offered_packets < MIN_OFFERED_PACKET_SAMPLE
        ):
            continue
        measurements.append((offered, max(0.0, delivered)))

    return tuple(measurements) if measurements else None


def _channel_receive_rates(
    scene: SceneData,
    channel: EntityRecord,
) -> tuple[float, float] | None:
    """Check both endpoints, including the direction without a send sample."""
    connected = channel.relations.get("connects")
    if not isinstance(connected, list) or len(connected) != 2:
        return None
    if str(connected[0]) == str(connected[1]):
        return None
    rates: list[float] = []
    for interface_id in connected:
        interface = scene.entity("interface", str(interface_id))
        if interface is None or interface.relations.get("channel") != [channel.entity_id]:
            return None
        rate = _number(interface.properties, "rx_rate_mbps")
        if rate is None or rate < 0:
            return None
        rates.append(rate)
    return rates[0], rates[1]


def _channel_has_observed_outage(scene: SceneData, channel: EntityRecord) -> bool:
    rates = _channel_receive_rates(scene, channel)
    return (
        rates is not None
        and max(rates) <= FLOAT_TOLERANCE
        and _channel_directional_measurements(scene, channel) is not None
    )


def infer_channel_state(scene: SceneData, channel: EntityRecord) -> str | None:
    original_capacity = _number(channel.properties, "original_capacity_mbps")
    current_throughput = _maximum_channel_throughput(scene, channel)
    if (
        None in (original_capacity, current_throughput)
        or original_capacity <= 0
        or current_throughput < -FLOAT_TOLERANCE
        or current_throughput > original_capacity + FLOAT_TOLERANCE
    ):
        return None

    # Path overlap and zero throughput do not establish a local outage. There
    # must be a sampled send attempt, no peer delivery, and no delivery in the
    # reverse direction contradicting a static channel outage.
    if _channel_has_observed_outage(scene, channel):
        return "disabled"

    receive_rates = _channel_receive_rates(scene, channel)
    if receive_rates is None or max(receive_rates) <= FLOAT_TOLERANCE:
        return None

    throughput_ratio = current_throughput / original_capacity
    if throughput_ratio >= SATURATION_THRESHOLD:
        return "saturated"
    measurements = _channel_directional_measurements(scene, channel)
    if measurements is None:
        return None
    if any(delivered <= FLOAT_TOLERANCE for _, delivered in measurements):
        return None
    if any(
        delivered
        < min(original_capacity, offered) * DEGRADATION_EVIDENCE_THRESHOLD
        for offered, delivered in measurements
    ):
        return "degraded"

    # Normal describes service under the current load, not unchanged physical
    # capacity. A capacity reduction that still serves this load is normal.
    return "normal"


def _complete_path_channels(
    scene: SceneData,
    flow: EntityRecord,
) -> list[EntityRecord] | None:
    explicit_channel_ids = flow.relations.get("path_channels")
    if explicit_channel_ids is not None:
        if not isinstance(explicit_channel_ids, list) or not explicit_channel_ids:
            return None
        channel_ids = [str(channel_id) for channel_id in explicit_channel_ids]
        if any(not channel_id for channel_id in channel_ids):
            return None
        if len(set(channel_ids)) != len(channel_ids):
            return None
        channels = scene.channels_on_flow_path(flow)
        if [channel.entity_id for channel in channels] != channel_ids:
            return None
        return channels

    path_nodes = [str(node_id) for node_id in flow.relations.get("path_nodes", [])]
    if len(path_nodes) < 2:
        return None
    discovered = scene.channels_on_flow_path(flow)
    ordered: list[EntityRecord] = []
    for source, destination in zip(path_nodes, path_nodes[1:]):
        pair = {source, destination}
        matches = [
            channel
            for channel in discovered
            if set(scene.channel_endpoint_nodes(channel)) == pair
        ]
        if len(matches) != 1:
            return None
        ordered.append(matches[0])
    return ordered


def _complete_flow_path(
    scene: SceneData,
    flow: EntityRecord,
) -> tuple[list[str], list[EntityRecord]] | None:
    raw_path_nodes = flow.relations.get("path_nodes")
    if not isinstance(raw_path_nodes, list):
        return None
    path_node_ids = [str(node_id) for node_id in raw_path_nodes]
    if (
        len(path_node_ids) < 2
        or any(not node_id for node_id in path_node_ids)
        or len(set(path_node_ids)) != len(path_node_ids)
    ):
        return None
    source_node_id = str(flow.relations.get("source_node", ""))
    destination_node_id = str(flow.relations.get("destination_node", ""))
    if (
        path_node_ids[0] != source_node_id
        or path_node_ids[-1] != destination_node_id
        or any(scene.entity("node", node_id) is None for node_id in path_node_ids)
    ):
        return None

    channels = _complete_path_channels(scene, flow)
    if channels is None or len(channels) + 1 != len(path_node_ids):
        return None
    for index, channel in enumerate(channels):
        if set(scene.channel_endpoint_nodes(channel)) != {
            path_node_ids[index],
            path_node_ids[index + 1],
        }:
            return None
    return path_node_ids, channels


def infer_node_state(scene: SceneData, node: EntityRecord) -> str | None:
    """Infer node state from faults of its own interfaces.

    Confirmed failure of every interface is node_down, regardless of the physical
    cause. Partial failure needs both a failed and a working interface; silence
    or an external link outage alone cannot establish a local interface fault.
    """
    raw_interfaces = node.relations.get("interfaces")
    if not isinstance(raw_interfaces, list) or not raw_interfaces:
        return None
    interface_ids = {str(interface_id) for interface_id in raw_interfaces}
    if len(interface_ids) != len(raw_interfaces) or interface_ids != {
        interface.entity_id
        for interface in scene.entities("interface")
        if node.entity_id in interface.relations["node"]
    }:
        return None

    states: list[str | None] = []
    for interface_id in interface_ids:
        interface = scene.entity("interface", interface_id)
        if interface is None or interface.relations["node"] != [node.entity_id]:
            return None
        states.append(infer_interface_state(scene, interface))

    if all(state == "disabled" for state in states):
        return "node_down"
    if "disabled" in states and any(state in {"normal", "saturated"} for state in states):
        return "interface_fault"
    if all(state in {"normal", "saturated"} for state in states):
        return "normal"
    return None


def infer_interface_state(scene: SceneData, interface: EntityRecord) -> str | None:
    channel_ids = interface.relations["channel"]
    # Aggregate interface counters cannot establish delivery on each of several
    # channels. The current evidence rules require one point-to-point channel.
    if len(channel_ids) != 1:
        return None
    channel = scene.entity("channel", channel_ids[0])
    if (
        channel is None
        or interface.entity_id not in channel.relations.get("connects", [])
        or len(channel.relations.get("connects", [])) != 2
        or len(interface.relations["node"]) != 1
    ):
        return None

    tx_packets = _number(interface.properties, "tx_packets")
    rx_packets = _number(interface.properties, "rx_packets")
    tx_rate = _number(interface.properties, "tx_rate_mbps")
    rx_rate = _number(interface.properties, "rx_rate_mbps")
    if any(value is None or value < 0 for value in (tx_packets, rx_packets, tx_rate, rx_rate)):
        return None
    if any(
        (packets == 0) != (rate <= FLOAT_TOLERANCE)
        for packets, rate in ((tx_packets, tx_rate), (rx_packets, rx_rate))
    ):
        return None

    if tx_packets == 0 and rx_packets == 0:
        offered = _number(interface.properties, "offered_rate_mbps")
        offered_packets = _number(interface.properties, "offered_packets")
        dropped = _number(interface.properties, "tx_drop_packets")
        if (
            offered is not None and offered > FLOAT_TOLERANCE
            and offered_packets is not None and offered_packets >= MIN_OFFERED_PACKET_SAMPLE
            and dropped is not None and MIN_OFFERED_PACKET_SAMPLE <= dropped <= offered_packets
        ):
            return "disabled"
        return None

    queue_size = _number(interface.properties, "queue_size_packets")
    queue_current = _number(interface.properties, "queue_current_packets")
    if (
        None in (queue_size, queue_current)
        or queue_size <= 0
        or not 0 <= queue_current <= queue_size
    ):
        return None
    if queue_current / queue_size >= SATURATION_THRESHOLD:
        return "saturated"
    return "normal"


def infer_channel_failure_locations(
    scene: SceneData,
    channel: EntityRecord,
) -> tuple[str, ...] | None:
    """Distinguish failed local interfaces from a failed transmission channel.

    Offered traffic is not a physical transmission. A failed interface has no
    actual receive or transmit activity and needs local attempted/drop evidence.
    Channel failure instead requires sampled actual transmissions at both ends
    with no reception at either end. A single active sender cannot distinguish
    channel failure from failure of its silent peer interface or node.
    """
    connected = channel.relations.get("connects")
    if (
        not isinstance(connected, list)
        or len(connected) != 2
        or any(not isinstance(interface_id, str) or not interface_id for interface_id in connected)
        or connected[0] == connected[1]
    ):
        return None
    interfaces: list[EntityRecord] = []
    for interface_id in connected:
        interface = scene.entity("interface", interface_id)
        if (
            interface is None
            or interface.relations["channel"] != [channel.entity_id]
            or len(interface.relations["node"]) != 1
        ):
            return None
        interfaces.append(interface)
    if interfaces[0].relations["node"] == interfaces[1].relations["node"]:
        return None

    failed_interfaces = tuple(sorted(
        interface.entity_id
        for interface in interfaces
        if infer_interface_state(scene, interface) == "disabled"
    ))
    if failed_interfaces:
        return failed_interfaces

    for interface in interfaces:
        tx_packets = _number(interface.properties, "tx_packets")
        tx_rate = _number(interface.properties, "tx_rate_mbps")
        rx_packets = _number(interface.properties, "rx_packets")
        rx_rate = _number(interface.properties, "rx_rate_mbps")
        if (
            tx_packets is None or tx_packets < MIN_OFFERED_PACKET_SAMPLE
            or tx_rate is None or tx_rate <= FLOAT_TOLERANCE
            or rx_packets != 0
            or rx_rate is None or not 0 <= rx_rate <= FLOAT_TOLERANCE
        ):
            return None
    return (channel.entity_id,)


def infer_entity_state(scene: SceneData, entity: EntityRecord) -> str | None:
    if entity.entity_type == "node":
        return infer_node_state(scene, entity)
    if entity.entity_type == "channel":
        return infer_channel_state(scene, entity)
    if entity.entity_type == "interface":
        return infer_interface_state(scene, entity)
    if entity.entity_type == "data_flow":
        return infer_flow_state(scene, entity)
    return None


def infer_bandwidth_constraint(scene: SceneData, flow: EntityRecord) -> str | None:
    channels = _complete_path_channels(scene, flow)
    demand = _number(flow.properties, "demand_mbps")
    if channels is None or demand is None or demand <= 0:
        return None

    saturated_capacities: list[float] = []
    for channel in channels:
        original_capacity = _number(
            channel.properties,
            "original_capacity_mbps",
        )
        current_throughput = _maximum_channel_throughput(scene, channel)
        if (
            None in (original_capacity, current_throughput)
            or original_capacity <= 0
            or current_throughput < -FLOAT_TOLERANCE
            or current_throughput > original_capacity + FLOAT_TOLERANCE
        ):
            return None

        if current_throughput / original_capacity >= SATURATION_THRESHOLD:
            saturated_capacities.append(original_capacity)

    if not saturated_capacities:
        return None
    bottleneck_capacity = min(saturated_capacities)
    if bottleneck_capacity < demand:
        return "insufficient_channel_capacity"
    return "traffic_congestion"


def infer_congestion_pattern(scene: SceneData, flow: EntityRecord) -> str | None:
    channels = _complete_path_channels(scene, flow)
    if channels is None:
        return None
    states = [infer_channel_state(scene, channel) for channel in channels]
    if any(state not in {"normal", "saturated"} for state in states):
        return None
    saturated_count = sum(state == "saturated" for state in states)
    if saturated_count == 1:
        return "single_channel_bottleneck"
    if saturated_count >= 2:
        return "multi_channel_saturation"
    return None


def infer_channel_saturation_cause(
    scene: SceneData,
    channel: EntityRecord,
) -> str | None:
    if infer_channel_state(scene, channel) != "saturated":
        return None

    raw_carried_flows = channel.relations.get("carries")
    if not isinstance(raw_carried_flows, list) or not raw_carried_flows:
        return None
    carried_flow_ids: list[str] = []
    for raw_carried_flow in raw_carried_flows:
        if isinstance(raw_carried_flow, dict):
            flow_id = str(raw_carried_flow.get("data_flow_id", ""))
            bandwidth = _number(raw_carried_flow, "bandwidth_mbps")
            if not flow_id or bandwidth is None or bandwidth < -FLOAT_TOLERANCE:
                return None
            carried_flow_ids.append(flow_id)
        else:
            # Keep existing Twin files readable until they are regenerated.
            carried_flow_ids.append(str(raw_carried_flow))
    if any(not flow_id for flow_id in carried_flow_ids):
        return None
    if len(set(carried_flow_ids)) != len(carried_flow_ids):
        return None

    flows_on_path: set[str] = set()
    for flow in scene.entities("data_flow"):
        path_channels = _complete_path_channels(scene, flow)
        if path_channels is None:
            explicit_ids = flow.relations.get("path_channels")
            if isinstance(explicit_ids, list) and channel.entity_id in {
                str(channel_id) for channel_id in explicit_ids
            }:
                return None
            continue
        if any(path_channel.entity_id == channel.entity_id for path_channel in path_channels):
            flows_on_path.add(flow.entity_id)
    if flows_on_path != set(carried_flow_ids):
        return None

    demands: list[float] = []
    for flow_id in carried_flow_ids:
        flow = scene.entity("data_flow", flow_id)
        if flow is None:
            return None
        demand = _number(flow.properties, "demand_mbps")
        if demand is None or demand <= 0:
            return None
        demands.append(demand)

    largest_demand = max(demands)
    other_demand = sum(demands) - largest_demand
    if largest_demand > other_demand:
        return "single_large_flow"
    return "multiple_flow_aggregation"


def infer_bottleneck(scene: SceneData, flow: EntityRecord) -> str | None:
    channels = _complete_path_channels(scene, flow)
    if channels is None or len(channels) < 2:
        return None
    states = [infer_channel_state(scene, channel) for channel in channels]
    if any(state not in {"normal", "saturated"} for state in states):
        return None
    saturated = [
        channel.entity_id
        for channel, state in zip(channels, states)
        if state == "saturated"
    ]
    return saturated[0] if len(saturated) == 1 else None


def infer_flow_failure_locations(
    scene: SceneData,
    flow: EntityRecord,
) -> tuple[str, ...] | None:
    """Locate observed interruptions on this flow's declared path.

    Keep node, interface, and channel locations distinct. A link operating
    outage alone cannot locate its cause. Confirmed failure of every interface
    is one node_down location covering those interfaces; unsampled downstream silence
    is not an interruption observation. Multiple locations are allowed,
    independent of injected faults or events on unrelated paths.
    """
    tx_packets = _number(flow.properties, "tx_packets")
    if (
        infer_flow_state(scene, flow) != "failed"
        or tx_packets is None
        or tx_packets < MIN_OFFERED_PACKET_SAMPLE
    ):
        return None
    path = _complete_flow_path(scene, flow)
    if path is None:
        return None
    path_node_ids, path_channels = path
    if len(path_channels) < 2:
        return None
    failed_nodes = {
        node_id
        for node_id in path_node_ids
        if (node := scene.entity("node", node_id)) is not None
        and infer_node_state(scene, node) == "node_down"
    }
    failed_entities = set(failed_nodes)
    for channel in path_channels:
        locations = infer_channel_failure_locations(scene, channel)
        for entity_id in locations or ():
            interface = scene.entity("interface", entity_id)
            if interface is not None and failed_nodes.intersection(interface.relations["node"]):
                continue
            failed_entities.add(entity_id)
    return tuple(sorted(failed_entities))


def infer_flow_failure_cause(scene: SceneData, flow: EntityRecord) -> str | None:
    # The current dataset has a single-ID answer contract. This is an admission
    # check on observed locations, not an assumption of one fault in the scene.
    locations = infer_flow_failure_locations(scene, flow)
    return locations[0] if locations is not None and len(locations) == 1 else None
