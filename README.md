# SceneBuilder

SceneBuilder 用于批量构建网络实验数据。它将拓扑与随机配置转换为可供 ns-3 读取的网络
场景，运行内置的 ns-3.48 仿真生成数字孪生体，并从孪生体生成带标签的问题数据。所有
步骤统一通过项目根目录的 `main.py` 执行。

## 运行指令

完整流程依次运行：

```bash
cd /home/lb/STN/SceneBuilder

# 0. 首次克隆后解压并初始化 ns-3（已解压到 ns-3/ 时直接运行 python main.py init）
python main.py init -p ./ns-allinone-3.48.tar.bz2

# 1. 按全部场景配置生成原始场景输入
python main.py scenes

# 2. 生成原始 Twin
python main.py twin -t origin

# 3. 生成分析问题
python main.py questions -t analysis -c configs/question_generator.yaml

# 4. 生成预测场景及 Twin
python main.py twin -t prediction

# 5. 生成预测问题
python main.py questions -t prediction -c configs/question_generator.yaml

# 6. 生成优化候选场景及 Twin
python main.py twin -t optimization

# 7. 生成优化问题
python main.py questions -t optimization -c configs/question_generator.yaml

# 8. 按场景隔离划分演化集和测试集
python main.py split -c configs/dataset_split.yaml
```

上例依次使用 `configs/scenes/` 下全部 YAML 配置生成场景，当前分别位于
`generated/Abilene/` 和 `generated/Geant2012/`。`twin` 和 `questions` 不传 `--scene-root` 时会
处理 `generated/` 下全部已有网络。只处理 Geant2012 时：

```bash
python main.py scenes -c configs/scenes/Geant.yaml
python main.py twin -t origin --scene-root generated/Geant2012
python main.py questions -t analysis --scene-root generated/Geant2012
python main.py split --scene-root generated/Geant2012
```

只生成 Geant2012 的预测、优化 Twin 时，也传入相同的 `--scene-root`；省略参数会处理全部网络。
问题生成会为各网络分别保存问题列表；数据集划分仍按配置或显式 `--scene-root` 选择目录。
两套生成内容独立保存；`split` 的演化集、测试集输出目录仍由划分配置决定，切换拓扑
不会自动更换输出目录，运行前仍须保证这些目录为空。

命令格式为：

```bash
python main.py <模式> [选项]
```

可用模式：

- `init`：配置并编译已有的 ns-3 源码；加 `-p` 可先从压缩包解压。
- `scenes`：生成网络场景的原始输入。
- `twin`：生成 `origin`、`prediction` 或 `optimization` Twin。
- `questions`：从已有 Twin 和标签生成问题。
- `split`：按问题模板分别划分演化集和测试集。
- `clean`：默认清理全部拓扑的生成数据并调用 ns-3 clean；可用 `-o` 只清理指定数据层。

### 0. 初始化 ns-3

首次从 Git 克隆项目、尚未解压 ns-3 时，用 `-p` 传入压缩包路径：

```bash
python main.py init -p ./ns-allinone-3.48.tar.bz2
```

如果 ns-3 已经解压到项目的 `ns-3/` 目录，但还没有初始化，直接运行：

```bash
python main.py init
```

带 `-p` 时，命令会自动识别压缩包内的 ns-3 源码根目录，将内容解压到项目的
`ns-3/`，并跳过 Git 仓库中已有的自定义 `scratch/` 和 `contrib/` 文件。不带 `-p`
时，直接使用 `ns-3/` 中已有的源码，不再询问压缩包路径。两种方式都会依次执行：

```bash
./ns3 configure --enable-python-bindings --build-profile=debug
./ns3 build
```

任一命令执行失败都会使 `init` 返回失败。如果 `ns-3/ns3` 已经存在，带 `-p`
的命令会拒绝再次解压，避免混合不同版本的源码；此时直接运行 `python main.py init`
即可配置并编译，也可用于重试之前失败的初始化。未解压源码时直接运行 `init`，
命令会提示使用 `-p` 提供压缩包。`scenes` 和 `twin` 在缺少可执行的 ns-3 启动器时，
会停止并提示先执行 `init`。

### 1. 生成场景

```bash
# 全部场景配置
python main.py scenes
# 只使用指定配置
python main.py scenes -c configs/scenes/Abilene.yaml
```

省略 `-c/--config` 时，按文件名顺序执行 `configs/scenes/` 下全部 `.yaml`、`.yml`
配置；显式指定 `-c` 时只生成该配置。每个配置仍使用自身的场景数量、随机种子和输出目录。

`output_root` 是生成内容的公共根目录，下一层使用拓扑文件名（不含扩展名）。
默认配置的场景原始输入位于：

```text
/home/SceneBuilder/generated/Abilene/origin/input
```

每次使用配置中 `topology.file` 指定的一个拓扑文件，生成 `scenes_per_topology` 个场景。
所有场景使用相同的节点和连接结构，流量、链路参数和故障等仍按配置随机生成；
配置与拓扑文件不变时，使用相同的 `seed` 可以复现生成结果。

`scenes` 不会覆盖或清理任何已有内容。只要该拓扑的输出目录中已经存在文件或目录，
命令就会立即停止并提示先运行对应配置的清理命令。只清理 Abilene 使用：

```bash
python main.py clean -o scenes --scene-root generated/Abilene
```

清理后才能重新生成场景。其他拓扑目录不受影响。

### 2. 生成 Twin

生成原始 Twin：

```bash
python main.py twin -t origin
```

不传 `--scene-root` 时，自动处理 `generated/` 下所有包含原始场景输入的网络目录，
例如 `generated/Abilene/` 和 `generated/Geant2012/`；直接位于 `generated/origin/input/`
的场景也会纳入。`--scene-root generated/Geant2012` 则只处理该网络。
这一默认行为同时适用于 `origin`、`prediction`、`optimization` 三种 Twin 类型，
不再由问题配置中的 `scenes_root` 限定为某个网络。
下文的 `origin/`、`predict/` 和 `opt/` 路径均相对于选定的拓扑目录。

使用 4 个线程并发生成（预测和优化 Twin 同样支持 `--threads`）：

```bash
python main.py twin -t origin --threads 4
python main.py twin -t prediction --threads 4
python main.py twin -t optimization --threads 4
```

场景由线程池分配，每个线程启动一个独立的 ns-3 进程，完成后继续领取下一个场景。
一次命令只编译一次；多个网络依次处理，每次仿真禁用隐式编译，避免并发操作构建目录。
默认使用 1 个线程；并发数不会超过场景数量，并发日志带有场景标识。
默认遇到失败后停止启动新场景，已运行的场景会正常结束；指定 `--continue-on-error`
可继续处理其余场景。

原始场景输入从 `origin/input/<scene_id>/` 读取，生成的 Twin 扁平保存为
`origin/scenes/<scene_id>.jsonl`，标签保存到对应的
`origin/input/<scene_id>/labels.jsonl`。`origin/scenes` 中只保存 Twin 文件。

Twin 不导出接口的 `rx_drop_packets`：旧字段混合了故障注入错误模型与 IPv4
丢弃事件，包含真实失效设备无法上报的接收丢弃，不能作为可采集证据。
所有接口统一省略该字段；保留发送侧的 `tx_drop_packets`、收发包数和速率等字段。
接口 `tx_packets`、`tx_rate_mbps` 只统计实际开始物理发送的流量，
`offered_packets`、`offered_rate_mbps` 单独统计本节点在 IPv4 层尝试交给该出口的流量。
故障接口从仿真开始就停止实际收发，其发送包数和发送速率为 0；节点仍可产生发送尝试，
也可通过其他正常接口发送。节点故障统一通过全部接口的设备门控实现，不额外关闭 IPv4
接口或删除静态路由，因此与全部接口分别故障具有相同的流量观测。业务向故障接口提交的
流量保留为 `offered` 和发送丢弃，实际收发仍为零。旧版节点故障曾额外关闭 IPv4 接口，
会丢失这些发送尝试；已有 Twin 需要重新仿真，不能仅重建问题或解释。

Twin 命令不会删除或覆盖已有 Twin、标签、预测派生场景或问题。只要目标输出已经存在，
命令就会停止并提示先清理对应分组，例如 `python main.py clean -o twin -t origin`。旧版
`origin/scenes/<scene_id>/` 中仍有 Twin 时会在迁移前拒绝执行；显式清理 Twin 后，
下一次 `twin -t origin` 才会把保留下来的原始输入迁移到 `origin/input/<scene_id>/`。

生成预测场景及 Twin：

```bash
python main.py twin -t prediction
```

该命令从具有完整原始 Twin 和标签的 origin 场景中选择事件，将变更施加到
复制的静态输入并写入 `predict/input/<scene_id>/`，然后将预测 Twin 写入
`predict/scenes/<scene_id>.jsonl`。模板文件的 `events` 列表声明节点故障、信道故障和数据流需求变化三类事件。
每类事件的三个问题模板共用同一组 Twin。节点故障使所有本地接口停止收发。
信道故障使该信道无法交付，端点仍可发送。
同一个无物理故障的 origin 可以派生多个 predict。每个 predict 都从该 origin 独立施加一个事件。

准备阶段会立即输出配置加载、原始场景扫描和读取进度，随后显示各类变更的输入生成数量及
累计耗时；处理中约每 5 秒更新一次，阶段结束时输出汇总。全部预测输入准备完成后才启动
ns-3 仿真。`--threads` 控制后续仿真的并发进程数，`-s` 是仿真缩放系数；预测场景数量由
`options.scenes_per_event` 控制。

节点和信道故障分别在全部可用 origin 中筛选符合 `normal_to_saturated` 和 `normal_to_congested` 的位置。
前者寻找正常信道中发送速率达到容量 80% 至不足 95% 的方向，后者寻找已有排队且有正常流通过的发送出口。
如果有流在到达该出口之前遇到竞争，则筛选能切断竞争流、保留目标流路径的上游故障位置。
每次从仍有候选的倾向中等概率抽取一个，优先选择同类事件派生次数较少的 origin。同一 origin 的同一故障位置只使用一次。
当两种倾向的候选都用完时，剩余配额用于普通随机故障。定向事件的 `sampling_preference` 记录抽到的倾向，
普通故障的该字段为 `null`，`used_preference` 为 `false`。`questions -t prediction` 根据已完成的 origin/predict 场景对的实际观测出题，标签候选不足时保留缺额。

负载变化事件按原始 Twin 状态分层抽样。默认 `load_change_saturated_flow_ratio: 0.5`，
一半事件选取路径经过饱和信道或接口的流，另一半选取状态正常且路径上没有饱和信道或接口的流。
饱和路径组为 TP0008 的 `saturated_to_normal` 保留与该标签题数相同的定向名额，当前为 7 个。
在有观测证据的饱和信道上，优先选取繁忙方向实际带宽占比大的流。根据同方向其他流的需求和实测带宽，
在配置的倍率范围内降低所选流的需求，使预计负载低于容量的 95%。定向事件以 `sampling_preference` 和 `preferred_channel_id` 记录倾向及目标信道。
剩余名额（含定向候选不足的名额）在各自分组内随机选流，并从 `load_change_multiplier_range` 随机取倍率，默认范围为 `[0.0, 3.0]`。
`source_flow_class` 记录分组。问题给出变更后的具体 Mbps 值，答案由前后两个 Twin 的实测结果确定。

生成优化场景 Twin：

```bash
python main.py twin -t optimization
```

该命令从具有完整 Twin 和标签的 origin 场景中构造优化候选组，不因存在物理故障而跳过
整个场景。每组包含一个不施加动作的上下文场景和至少两个候选动作场景；上下文 Twin 直接
复用对应 origin Twin，候选场景保留相同的背景故障并分别运行 ns-3，互不叠加动作。扩容
候选必须是当前仍可运行的信道，路由候选的完整结果路径必须避开已禁用的节点、信道和接口。
故障修复使用正常 origin 作为共同背景，不生成双故障 Twin，而是生成两个只包含一个剩余
故障的候选 Twin。
目前实现：

- `TO0001` 信道扩容：选择某个节点上至少两条有流量经过的相邻信道，把每条候选信道分别
  扩容到问题中相同的绝对容量，比较全网所有接收端数据流吞吐量之和。
- `TO0002` 路由调整：固定一个当前转发节点和一个目的节点，从至少两个直连且经由正常
  路径可达的候选下一跳中选择；每个候选只替换路由矩阵中的一个表项，比较所有发往该目的
  节点的数据流的接收吞吐量之和。其余路由表项和背景故障全部保持不变。原路径正常时选择
  拥塞场景，原路径故障时允许候选路由绕开故障。
- `TO0003/TO0004`：复用 TO0001 的信道扩容候选 Twin，分别优化全网所有流的包加权平均
  端到端延迟和聚合丢包率。
- `TO0005/TO0006`：复用 TO0002 的单路由表项候选 Twin，分别优化发往指定目的节点的流的
  包加权平均端到端延迟和聚合丢包率。
- `TO0007/TO0008/TO0009`：从正常 origin 中选择两个互不属于同一故障域、影响的数据流集合
  不完全相同且位于数据流作用范围内的故障实体，并将故障统一设为 `disabled`。候选一只注入
  故障 B，表示修复 A 后的状态；候选二只注入故障 A，表示修复 B 后的状态，分别比较全网
  吞吐量、全网包加权平均延迟和全网聚合丢包率。

候选动作、目标流集合和问题占位符都记录在 `opt/input/<scene_id>/metadata.json`。该命令
会创建派生输入，因此不支持 `--dry-run`；为了保证候选间可比，也不允许用 `--stop-time`
覆盖仿真时长。

### 3. 生成问题

分析问题：

```bash
python main.py questions -t analysis -c configs/question_generator.yaml
```

预测问题：

```bash
python main.py questions -t prediction -c configs/question_generator.yaml
```

优化问题：

```bash
python main.py questions -t optimization -c configs/question_generator.yaml
```

`-c` 默认使用 `configs/question_generator.yaml`。不传 `--scene-root` 时，自动遍历
`generated/` 下具有对应场景输入的全部网络，分别生成问题并保存到各自的目录；
也支持直接位于 `generated/origin/`、`generated/predict/`、`generated/opt/` 的场景。
例如 analysis 会分别处理 Abilene 和 Geant2012 的 origin 输入及 Twin。
只为指定网络生成问题时，传入 `--scene-root`：

```bash
python main.py questions -t analysis \
  -c configs/question_generator.yaml \
  --scene-root generated/Geant2012
```

分析问题允许使用部分完成的 origin Twin；命令会报告已使用和跳过的场景数。只有没有
任何完整场景时才会要求先运行 `python main.py twin -t origin`。预测问题同样允许部分完成：
使用原始和预测 Twin 及两侧 `input/<scene>/labels.jsonl` 都存在的场景对，跳过未完成的
场景对，并报告使用和跳过数量；只有没有完整场景对时才要求先生成 Twin。无需等全部预测
场景跑完。问题通过比较变更前后的 Twin 生成实际满足目标变化的答案。
预测状态题和吞吐量题均沿用分析分类题的规则，按模板声明的标签尽量均分配额：
每模板 20 题时，三分类为 7/7/6，四分类为 5/5/5/5。只采集真实结果和证据符合
目标标签的候选；不足时少出题并按标签报告缺口，不用其他标签补满，也不补造标签。
每个 Twin 对同一模板的同一标签最多贡献一道题，达到该标签配额后停止。
信道扩容和路由调整问题比较同一候选组的上下文 Twin 和全部候选 Twin。
最优候选相对原场景存在超过阈值的正向提升，并且领先第二名
超过胜出阈值时生成其实体 ID，否则跳过该样本。故障修复问题只比较两个单故障候选 Twin
的绝对结果，不使用正常 context 作为改善基准；两个修复结果没有形成唯一最优时也跳过。
TO0001/TO0003/TO0004 的标签是 `Cxxxx` 信道 ID，TO0002/TO0005/TO0006 的标签是问题中
列出的 `Nxxxx` 下一跳节点 ID，TO0007/TO0008/TO0009 的标签是应当修复的节点、信道或
接口 ID。
问题的 `scene_name` 指向未施加动作的上下文 Twin，候选 Twin 只用于离线计算标签。

问题生成不会删除或覆盖已有问题列表。某个网络的目标问题输出已经存在，或生成失败时，
会报告该目录的错误并继续处理其余网络；有任何失败时命令最终返回非零状态。
需要重新生成已有问题时，可先按类型清理（加 `--scene-root` 可只清理一个网络）：

```bash
python main.py clean -o questions -t analysis
```

问题模板使用稳定的 `template_id`：分析、预测和优化模板分别使用 `TA`、`TP`、`TO`
前缀。每道具体问题使用独立的 `question_id`，格式为 `Q00000001`；同一个模板可以生成
多道具体问题。

### 4. 划分演化集和测试集

演化集供 STN 更新知识库或工具库。分析、预测和优化三类问题分别划分为演化集和测试集。
默认按演化集 60% / 测试集 40% 划分，比例来自 `configs/dataset_split.yaml` 的 `evolution_ratio: 0.6`：

```bash
python main.py split \
  -c configs/dataset_split.yaml \
  -r 0.6
```

配置文件和命令行比例都可以省略：

```bash
python main.py split
```

`configs/dataset_split.yaml` 配置：

- `question_config`：问题列表和生成场景根目录所使用的问题配置。
- `evolution_output_root`：演化集输出目录。
- `test_output_root`：测试集输出目录。
- `template_output_root`：演化集和测试集共用的问题模板目录。
- `seed`：可复现划分所使用的随机种子。
- `evolution_ratio`：分入演化集的问题比例，默认 `0.6`。

`-r` 是 `--evolution-ratio` 的简写，可覆盖配置文件比例，必须在 `0` 和 `1` 之间。
`--scene-root` 可指定待划分的拓扑目录，例如 `generated/Geant2012`；场景和问题均从
该目录读取，演化集、测试集和模板输出目录仍使用上述配置。

`evolution_output_root`、`test_output_root` 和 `template_output_root` 必须都不存在或为空。任一输出目录非空时，
`split` 会在创建临时数据前直接停止，不会删除或覆盖已有数据集；需要先显式清空对应目录
或在配置中改用新的输出路径。

每个任务按实际使用的场景整体划分，同一场景的所有问题只能进入演化或测试中的一侧。
分类模板同时保持模板和标签配额；实体定位模板按模板配额划分，不把实体 ID 当作类别。
analysis 默认目标为 125 题，证据充足时按默认比例分为演化 75 题、测试 50 题，
每个分类标签各 3/2 题；证据过滤后实际数量可能更少。
如果整组场景无法满足配额，明确报错，不通过拆分场景凑数。输出按
`analysis/prediction/optimization` 分任务，每个任务目录包含该任务的问题列表和
`scenes/`；其中 `scenes/` 直接保存问题涉及的 `<scene_id>.jsonl` Twin，不创建场景子目录，
也不复制原始输入、标签或其他文件。某个演化或测试分片中没有对应任务的问题时，不创建
该任务目录。三类任务模板只复制一份，集中保存在数据集根目录的 `question_template/` 中，
不会在 `evolution/` 和 `test/` 下重复保存。

默认配置输出到：

```text
/home/STN-Runtime/datasets/STN_tasks/
├── question_template/
│   ├── analysis.yaml
│   ├── prediction.yaml
│   └── optimization.yaml
├── evolution/
│   ├── analysis/
│   ├── prediction/
│   └── optimization/
└── test/
    ├── analysis/
    ├── prediction/
    └── optimization/
```

### 5. 分层清理

`-o/--object` 指定清理对象 `scenes`、`twin` 或 `questions`。`twin` 和 `questions`
可以再用 `-t/--type` 指定内部类型；省略 `-t` 会清理该对象下的全部类型。`scenes`
没有下级类型，不能搭配 `-t`。

清理全部拓扑的生成数据及 ns-3 编译产物：

```bash
python main.py clean
```

**警告：该命令默认删除 `generated/` 下全部拓扑数据，并在 `ns-3/` 中调用 `./ns3 clean`，
清除编译产物和构建缓存。之后需要重新运行 `python main.py init` 配置并编译 ns-3。**

只清理场景及其下游产物、保留 ns-3 编译产物：

```bash
python main.py clean -o scenes
```

该命令默认清空 `generated/` 中全部拓扑的场景输入、Twin、标签、派生输入和问题输出，
也包括直接位于 `generated/origin/` 等目录的产物。场景是最上游数据，因此 `-o scenes`
不会保留下游产物。只清理 Geant2012 的生成数据时指定目录：

```bash
python main.py clean -o scenes --scene-root generated/Geant2012
```

全量或场景清理也可用显式 `-c configs/scenes/Geant.yaml` 选择该配置的拓扑输出目录；
同时指定时以 `--scene-root` 为准。这些参数仅限定生成数据的范围；未指定 `-o` 时，
仍会调用 ns-3 clean 清理共享的编译产物。

只清理 Twin 层及其下游问题：

```bash
python main.py clean -o twin
```

该命令保留 `origin/input` 中的原始场景输入，删除 origin Twin 和标签、全部
`predict/input`、`predict/scenes`、`opt/input` 与 `opt/scenes`，并删除所有问题列表。
使用其他问题配置时可增加 `-c <question_config>`。
Twin 和问题清理默认遍历 `generated/` 下全部拓扑，包括只剩派生输入、Twin 或问题文件的目录。
只清理一个拓扑时使用 `--scene-root`，例如：

```bash
python main.py clean -o twin --scene-root generated/Geant2012
python main.py clean -o questions --scene-root generated/Geant2012
```

也可以只清理指定的 Twin 分组及其对应问题：

```bash
python main.py clean -o twin -t origin
python main.py clean -o twin -t prediction
python main.py clean -o twin -t optimization
```

- `clean -o twin -t origin`：保留 `origin/input` 原始输入，删除 origin Twin、标签和 analysis
  问题。
- `clean -o twin -t prediction`：删除全部 `predict/input`、`predict/scenes` 和 prediction 问题，不影响
  origin 和 opt。
- `clean -o twin -t optimization`：删除全部 `opt/input`、`opt/scenes` 和 optimization 问题，
  不影响 origin 和 predict。优化输入是从 origin 自动派生的，重新生成 Twin 时会重新构造。

三个分组相互独立；清理 origin 不会自动删除已有 prediction，清理 prediction 也不会删除
origin。

只清理问题：

```bash
python main.py clean -o questions
```

该命令只删除分析、预测和优化问题列表，以及兼容旧目录时发现的局部问题文件，
不删除场景输入、Twin 或标签。

也可以只清理一种问题：

```bash
python main.py clean -o questions -t analysis
python main.py clean -o questions -t prediction
python main.py clean -o questions -t optimization
```

三个命令分别只删除 analysis、prediction 或 optimization 的问题列表，
不会删除其他类型的问题，也不会删除任何场景输入、Twin 或标签。

所有生成命令都不会自动调用这些清理操作；清理只能由上述显式命令触发。

查看帮助：

```bash
python main.py --help
python main.py init --help
python main.py twin --help
python main.py questions --help
python main.py split --help
python main.py clean --help
```

## 环境准备

先安装 Python 依赖以及 ns-3 所需的编译工具：

```bash
cd /home/lb/STN/SceneBuilder
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

然后按“初始化 ns-3”一节运行 `init`，已有源码时直接配置并编译，尚未解压时加
`-p <压缩包路径>` 先解压。无需再手动执行 `./ns3 configure` 或 `./ns3 build`。

之后返回项目根目录运行 SceneBuilder：

```bash
cd /home/lb/STN/SceneBuilder
```

## 输出结构

```text
generated/
├── Abilene/
│   ├── origin/
│   │   ├── analysis_questions.jsonl
│   │   ├── input/
│   │   │   └── <original_scene_id>/
│   │   │       ├── metadata.json
│   │   │       ├── nodes.csv
│   │   │       ├── channels.csv
│   │   │       ├── interfaces.csv
│   │   │       ├── routing_matrix.csv
│   │   │       ├── traffic.jsonl
│   │   │       └── labels.jsonl
│   │   └── scenes/
│   │       └── <original_scene_id>.jsonl
│   ├── predict/
│   │   ├── prediction_questions.jsonl
│   │   ├── input/
│   │   │   └── <predicted_scene_id>/
│   │   │       └── 与原场景相同的输入文件及 labels.jsonl
│   │   └── scenes/
│   │       └── <predicted_scene_id>.jsonl
│   └── opt/
│       ├── optimization_questions.jsonl
│       ├── input/
│       │   ├── <optimization_context_scene_id>/
│       │   │   └── 未施加动作的上下文输入、优化候选元数据及 labels.jsonl
│       │   └── <optimization_candidate_scene_id>/
│       │       └── 仅施加一个候选动作的输入及 labels.jsonl
│       └── scenes/
│           ├── <optimization_context_scene_id>.jsonl
│           └── <optimization_candidate_scene_id>.jsonl
└── Geant2012/
    └── 与 Abilene 相同的 origin/、predict/、opt/ 结构
```

普通场景生成始终写入 `origin/input`，`twin -t origin` 将 Twin 写入 `origin/scenes`。
`twin -t prediction` 基于原场景创建新输入并分别写入 `predict/input` 和 `predict/scenes`；
`twin -t optimization` 创建上下文和候选输入并写入 `opt/input` 与 `opt/scenes`。三个
`scenes/` 目录都只保存以场景名命名的 Twin JSONL 文件。预测场景名末尾使用事件场景 ID，例如
`example_id2001_York_t2s_predict_E00000001`。三个目录中的数字场景 ID 共用同一编号空间。

场景输入文件的作用：

- `metadata.json`：场景来源、随机种子、生成规则和数量统计。
- `nodes.csv`：节点及其基础状态。
- `channels.csv`：节点之间的信道、原始容量和基础状态。
- `interfaces.csv`：独立接口实体、所属节点、信道、队列配置和基础状态。
- `routing_matrix.csv`：物理故障发生前，按初始完整拓扑计算出的静态出口接口索引；初始拓扑不可达时为 `-1`。后续物理故障不会重算或改写该文件。
- `traffic.jsonl`：场景中的数据流及其需求和流量模型。

`scenes/<scene_id>.jsonl` 是 ns-3 输出的数字孪生体。每行表示一个实体，例如节点、
接口、信道或数据流，包含实体 ID、属性和关系，不包含标签。

接口统一使用 `entity_type: "interface"`。接口的 `relations.node` 和
`relations.channel` 始终是实体 ID 列表，例如：

```json
{"entity_type":"interface","entity_id":"N0001IF000001","relations":{"node":["N0001"],"channel":["C0001"]}}
```

上例省略了 `properties`。当前有线点对点场景输出单元素列表；读取端保留全部关系，
不会只取第一个节点或信道。节点关系表示接口归属，通常只有一个节点；无线场景中
多个通信对端不等于多个归属节点。列表形式为后续扩展连接关系提供统一格式，
本次格式调整不改变当前点对点仿真。现有状态判定仍要求点对点证据，不会将
多信道接口的汇总计数误当作某一条信道的独立计数。

输入配置使用 `interfaces`，接口文件为 `interfaces.csv`，标识列为
`interface_id`，原始场景的接口故障配置使用 `interface_state_probabilities`。
旧配置和旧场景文件不自动转换，
已有数据需要按新格式重新生成，下游 Twin 读取端也需要使用新实体类型和列表关系。

数据流的 `demand_mbps` 和 `throughput_mbps` 都采用应用层有效载荷口径；
`throughput_mbps` 不包含 IPv4 和 UDP 头部。信道和接口的带宽统计仍表示网络实际承载的
数据量，因此保留相应协议开销。

`input/<scene_id>/labels.jsonl` 独立保存能够由分析问题生成器直接使用的答案。节点、接口、信道和数据流
状态分别写在 `node_state`、`interface_state`、`channel_state`、`data_flow_state` 行中，每行的
`label` 都是由 `{entity_id, label}` 构成的列表。节点状态有三种：

- `normal`：所有所属接口均正常工作。
- `interface_fault`：部分所属接口故障，且至少一个所属接口仍能正常工作。
- `node_down`：所有所属接口均故障，无论来自整机故障还是各接口分别故障；单接口节点也适用。

节点和接口的物理状态真值来自场景输入，但出题仍必须由 Twin 的公开观测独立验证。
接口 `disabled` 只表示接口自身或宿主节点故障导致不能实际收发；对端节点、对端接口或
外部信道故障不把本端接口标为 `disabled`，也不把本端节点标为故障。
信道状态描述当前负载下的运行表现：即使物理容量下降，只要下降后的容量仍能承载
当前负载，就标为 `normal`。容量下降且不足以承载当前负载时才标为 `degraded`；
负载取两个方向 `offered_rate_mbps` 的较大值，不将全双工两个方向相加。
没有对应问题模板的全网状态不写入
`labels.jsonl`。

四类实体状态行始终写出。其余条件型标签只有在当前场景至少存在一个有效答案时才写出；
不会保留 `label: []` 的空行。缺少某一条件型标签行表示该场景不能为对应题型提供候选，
不是 Twin 文件不完整。

`bottleneck` 行保存可确认的流瓶颈，格式为 `{data_flow_id, channel_id}`。仅当一条流的
完整路径至少包含两条信道、路径上恰好有一个 `saturated` 信道且其余信道全部为 `normal`
时才写入。单跳流不会产生瓶颈标签。

`data_flow_congestion_pattern` 行保存流路径的拥塞模式。路径链路全部为 `normal` 或 `saturated` 且恰好一条链路饱和时标记为 `single_channel_bottleneck`；至少两条链路饱和时标记为 `multi_channel_saturation`。路径无饱和链路，或包含 `disabled/degraded` 链路时不生成该标签。

信道的 `relations.carries` 保存经过该信道的数据流及其实际带宽占用，不再只是流 ID
列表。每个元素只包含 `data_flow_id` 和 `bandwidth_mbps`。带宽从该流在当前信道发送端
接口的 `PhyTxBegin` 统计，只有真正开始在物理信道上传输的数据包才计入；队列中提前丢弃
的数据包不占用信道带宽。同一方向所有 `carries.bandwidth_mbps` 之和就是该方向的当前
吞吐量；每条流在该信道上的方向由流的 `path_nodes` 和 `path_channels` 确定。

`channel_saturation_cause` 行保存饱和信道的流量构成原因，格式为 `{channel_id, label}`。对经过该信道的全部数据流按 `demand_mbps` 求和；若最大流的需求严格大于其余流需求之和，标记为 `single_large_flow`，否则标记为 `multiple_flow_aggregation`。非饱和信道或没有可确认经过流的信道不生成该标签。

`channel_unavailability_cause` 和 `interface_unavailability_cause` 分别保存不可用信道与接口的
故障来源，元素格式均为 `{entity_id, label}`。连接节点故障使用
`connected_node_fault`；接口自身故障使用 `interface_fault`；信道自身故障使用
`channel_fault`。信道同时存在多个不同类别的故障来源时不写入唯一原因标签。对于接口，
仅检查其宿主节点和接口自身的故障，宿主节点故障优先使用 `connected_node_fault`；
不把对端或外部信道不可用当成本端接口故障。实体并非 `disabled` 或来源不能唯一确定时
不写入该标签。这两类原因元数据不再对应当前分析模板；
`TA0010`、`TA0011` 已从模板和知识库移除。

`data_flow_bandwidth_constraint` 行保存数据流路径的带宽约束，并且只使用
`insufficient_channel_capacity` 和 `traffic_congestion` 两种标签。路径上任一方向当前
吞吐量达到原始容量 95% 的信道属于饱和瓶颈；存在多个时，以原始容量最小的信道为瓶颈
信道。瓶颈信道的原始容量严格小于流需求时标记为
`insufficient_channel_capacity`，否则标记为 `traffic_congestion`。信道是否退化不参与
这个二分类。

链路实体只公开 `properties.original_capacity_mbps` 和 `properties.delay_ms`。信道的两个
方向不再保存单独的吞吐量属性，而是根据 `carries` 中各流的实际带宽及其完整路径进行
分组求和；信道状态判断取两个方向中的较大总和。Twin 不公开当前吞吐量汇总、有效容量、
可用带宽或利用率。接口的 `tx_rate_mbps`、`tx_packets` 来自 `PhyTxBegin`，表示
实际开始物理发送的 IP 流量；`offered_rate_mbps`、`offered_packets` 表示本节点在 IPv4
层尝试交给该出口的流量。节点的发送统计仍表示 IPv4 发送尝试。
接口 `rx_rate_mbps`、`rx_packets` 是从链路实际接收并交付到 IPv4 层的流量。
可先比较本地发送尝试与实际发送，再逐跳比较实际发送与对端接收，区分本地停发和链路交付中断。

`data_flow_failure_cause` 行保存失败流路径上的不可用位置，格式为
`{data_flow_id, entity_id}`，其中 `entity_id` 可以是节点 ID、信道 ID 或完整接口 ID。
所有所属接口故障时用节点 ID 表示，节点与这些故障接口归并为一个 `node_down` 位置；
部分接口故障使用完整接口 ID（如 `N0001IF000001`），信道自身故障使用信道 ID。独立存在
的信道故障仍单独保留，即使它连接故障节点。外部信道不可用不等于本地接口故障，不能据此
归并成节点故障。标签使用状态真值：目标流为 `failed`、完整
路径至少包含两条信道且归并后恰好一个位置时才写入。多个位置不生成当前单答案标签。

分析问题的实体状态候选仅限数据流覆盖范围：节点必须出现在至少一条流的路径中，链路必须属于至少一条流的 `path_channels`，接口必须属于这些路径链路。未被任何流经过的实体不会被抽取。数据流实体通过 `path_nodes` 和 `path_channels` 显式保存故障前静态路由确定的完整路径；物理故障不会使这两个字段缩短、清空或改为备用路径。

分析问题从 `labels.jsonl` 读取真值，并对 `TA0001`–`TA0009` 全部执行证据过滤：只有
`question_generator/evidence.py` 根据 Twin 的公开属性和关系推导出的答案与真值一致时
才出题；缺失、矛盾或不能确定答案的候选直接跳过。当前九类分析标签与模板一一对应：

| 标签类型 | 问题模板 |
| --- | --- |
| `node_state` | `TA0001` |
| `channel_state` | `TA0002` |
| `interface_state` | `TA0003` |
| `data_flow_state` | `TA0004` |
| `data_flow_bandwidth_constraint` | `TA0005` |
| `data_flow_congestion_pattern` | `TA0006` |
| `channel_saturation_cause` | `TA0007` |
| `bottleneck` | `TA0008` |
| `data_flow_failure_cause` | `TA0009` |

问题生成器仍会检查标签引用的实体是否存在，并对实体状态题应用数据流覆盖
范围筛选。接口 `disabled` 不能只靠全零统计或链路不可用放行：需要本接口
`offered_packets` 至少 10、`offered_rate_mbps` 大于 0，同时实际收发包数和速率为 0，
且发送门控产生的 `tx_drop_packets` 至少 10，才能确认有发送需求却停止收发。
对端没有收到本接口实际发送的数据，只能说明交付中断，
不能据此认定本接口损坏；还需验证对端接口能实际发送，才可排除对端接口收发同时失效。
接口 `normal/saturated` 需要本地接口工作的观测和合法队列状态；
队列占用率达到 95% 时为 `saturated`，否则为 `normal`。缺少观测或全零空闲时跳过。

节点 `normal` 必须有覆盖所有所属接口的正常工作证据；单个接口可用不能证明整个节点
没有接口故障。`interface_fault` 必须同时确认至少一个本地接口失效、至少一个仍能工作。
所有所属接口都有故障证据时，统一判为 `node_down`，不再要求区分整机故障与各接口分别故障。
全零空闲观测不等于已确认接口故障；有故障接口但其余接口状态未知时，也不能确定是部分
还是全部故障。证据不足时跳过样本，不借用标签、故障注入元数据或场景故障数量来补充推理。

`TA0009` 只定位目标流路径上的可观测中断：流至少发送 10 个包而接收为零，且完整路径
至少有两条信道。逐跳区分本地发送尝试、实际发送和对端接收，以有效发送样本验证
本地停发或信道交付中断。接口有发送需求但实际收发均为零时，结合本地丢弃和节点活性
确认故障接口并返回完整接口 ID；信道两端接口都有实际发送样本而对应接收均为零时，
确认信道故障并返回信道 ID。仅单侧实际发送、对端没有接收仍不能排除对端接口故障。
全部所属接口均有故障证据时归并为节点位置；全部相邻接口或链路无流量本身不构成
接口故障证据。没有发送样本的下游零流量不算故障证据，也不要求
一个位置解释其他路径上的失败。内部允许多个位置；当前单答案题只保留观测确定一个位置、且与
标签一致的样本。单故障／双故障的生成概率不参与推断，未发送的流不用于证明中断位置。

信道通信不可用与信道自身故障应分别判断：端点接口故障也会使信道通信不可用，但故障
位置仍是接口。确认信道自身故障需要两端接口各有至少 10 个实际发送包、实际发送速率
大于 0，并且对应接收包数和速率均为 0；`offered_packets` 和节点发送尝试不能替代
实际接口发送。单向交付中断或空闲全零不能单独确定信道自身故障。
信道退化沿用 60% 的局部交付差额规则：有效发送尝试样本下，对端接收速率大于零且低于
`min(原始容量, 本地 offered_rate_mbps) × 0.60` 才构成退化候选证据。此处不能用
实际 `tx_rate_mbps` 替代发送尝试，否则限速后未能实际发送的负载会从证据中消失。
低吞吐量本身不够；这仍是聚合观测的筛选规则，不是有效容量或持续达到容量上限的
直接测量。`normal` 表示当前
负载下服务正常，不要求证明物理容量未下降：观测完整、有有效发送样本和正交付，且
不满足不可用、饱和或退化条件时，判为 `normal`。容量下降但仍够用属于正常情况；
缺少观测、无有效发送样本或存在单向零交付矛盾时仍跳过。
饱和证据使用 95% 阈值。拥塞模式和瓶颈定位还要求完整路径上的信道状态可判定，瓶颈
位置必须唯一。所有检查只筛选候选，不修改仿真真值标签。
必须通过比较两个 Twin 才能得到的预测问题标签，例如吞吐量、丢包数、时延或状态变化，
不写入 `labels.jsonl`，
而是在生成预测问题时按需计算。

若某类标签的场景数或答案分布不足以达到配置数量，生成器保留已生成的问题，并在命令行
报告实际数量。

全部分析候选以及执行证据校验的预测、优化候选在证据缺失、相互矛盾或不能支持唯一答案时
直接跳过，不生成 `unknown` 答案来补足数量。存在真值标签不等同于观测证据充足。

数据流状态为 `normal`（正常）、`congested`（拥塞）、`failed`（断连）。
有发送但没有任何接收时为 `failed`，它描述端到端交付，不等同于硬件故障；有接收且本流
记录到丢包时归为 `congested`。有接收且未记录丢包时，检查目标流路径上同方向发送接口的当前
队列：任一队列占用达到容量的 95% 时为 `congested`，否则为 `normal`。
不再用吞吐量是否达到需求的 95% 判断流状态，低速流的整包发送误差不会据此标为拥塞。
未发送或没有流统计时不输出状态标签，问题生成器也不把沉默当成断连。
队列占用是仿真结束时的快照；丢包是本流的累计观测，共用队列中其他流的丢包不能代替
本流丢包。无丢包流的正常/拥塞判断要求完整路径和同方向队列观测，证据缺失时跳过。

问题文件默认按 `scenes_root` 和类别派生到 `origin/`、`predict/`、`opt/` 下，也可通过各类别
的 `output_file` 显式指定。
默认分析问题分别写入各网络的 `origin/analysis_questions.jsonl`，例如
`generated/Abilene/origin/analysis_questions.jsonl` 和 `generated/Geant2012/origin/analysis_questions.jsonl`。

预测问题列表分别写入各网络的 `predict/prediction_questions.jsonl`，优化问题写入
`opt/optimization_questions.jsonl`。使用 `--scene-root` 时只处理该目录。每条预测记录除通用字段外，还包含：

- `original_scene_id`：变更前的原场景 ID。
- `predicted_scene_id`：基于原场景生成的新场景 ID。
- `scene_name`：为兼容通用问题读取逻辑，值与 `predicted_scene_id` 相同。

不再为每个场景单独写问题文件；每个网络的每种任务只保留一份问题列表。
预测场景的 `input/<scene_id>/metadata.json` 会记录来源场景、事件场景 ID 和静态变更
内容。所有问题类型都只在至少生成一道问题时创建 JSONL；问题列表为空时不会保留空文件。

## 配置说明

### 场景配置

各网络的场景配置集中在 `configs/scenes/`：`Abilene.yaml` 使用 `Abilene.gml`，
`Geant.yaml` 使用 `Geant2012.gml`。问题生成与数据集划分配置仍放在 `configs/` 下。
场景配置主要控制：

- `output_root`：场景输出的公共根目录，示例配置为 `../../generated`；实际输出追加拓扑文件名
  （不含扩展名），分别为 `generated/Abilene/` 和 `generated/Geant2012/`。
- `seed`：随机种子。
- `scenes_per_topology`：在指定拓扑上生成的场景总数。
- `max_topology_nodes`：指定拓扑允许的最大节点数，超限时直接报错。
- `scene_duration`：业务应用的运行时长。应用默认在第 1 秒启动，因此绝对仿真停止时刻为
  `1s + scene_duration`。
- `topology`：唯一的拓扑文件配置，`type` 支持 `topologyzoo` 和 `brite`，`file` 指定文件路径；
  可选的 `name` 默认为 `type`。
- `fault_generation`：全网正常、单故障和双故障的抽样概率，以及链路、接口物理故障的状态分布。被抽中的节点物理故障固定为崩溃 `disabled`。
- `link_generation`、`interfaces`、`routing`：信道、接口、队列和路由生成规则。
- `traffic_matrix`、`flow_feature`：流数量、需求大小和流量模型。

配置中的相对路径均相对于该 YAML 文件所在目录解析。

例如，使用固定的 Topology Zoo 拓扑：

```yaml
topology:
  type: topologyzoo
  file: ../../scene_generator/topologies/topologyzoo/Abilene.gml
```

旧配置中的 `topology_sources` 必须迁移为上述单个 `topology` 配置，不再扫描拓扑目录。

路由表先在无故障的初始完整拓扑上按加权最短路径生成，随后才抽取和施加节点、链路或接口物理故障。故障发生后不重算路由，也不自动切换备用路径；因此静态路径可能继续指向已经停用的节点、链路或接口。

原始输入中的节点 `state: disabled` 表示注入整机故障；节点状态标签则使用
`normal/interface_fault/node_down` 三态，区分所有接口正常、部分接口故障和全部接口故障。
接口物理故障会阻止实际收发，宿主节点仍可向该出口提交流量。外部链路不可用不会改成
节点或本地接口自身故障。仿真输入的故障位置不作为状态题的推理证据，证据不足时不出题。
不可用的静态路由仍可用于分析流量失败或提出路由表修改。
根因标签分别保留接口和信道故障，接口故障不会改写为所属信道故障。

### 问题配置

问题配置示例为 `configs/question_generator.yaml`，主要控制：

- `scenes_root`：数据集划分和直接调用生成库时使用的场景目录，默认 `../generated/Abilene`。
  `main.py questions` 默认遍历全部网络，不以该配置限定网络；`--scene-root` 可指定一个目录。
- `seed`：问题实体选择的随机种子。
- 顶层 `questions_per_template: 20`：统一设置每条模板期望生成的题数，三类任务共用，
  不配置模板编号或逐模板覆盖。分析分类题按模板声明的标签尽量均分，例如三分类为 7、7、6；
  定位题每模板 20 题。当前 9 个分析模板共目标 180 题。预测状态题和吞吐量题
  使用相同的标签配额规则；证据或候选不足时实际数量可能更少，不用其他标签补满。
- `template_file`：该类问题使用的模板文件。
- `output_file`：可选的 JSONL 输出位置；省略时按场景根目录和类别派生。
  `--scene-root` 会同步调整原根目录内的输出路径；显式指定在根目录外的输出保持不变。
- `enabled`：是否启用对应的问题类别。

问题生成阶段不会把模板复制到 `generated/`。运行 `split` 时，三类 `template_file` 才会
分别复制为 `STN_tasks/question_template/analysis.yaml`、`prediction.yaml` 和
`optimization.yaml`，供演化集和测试集共用。三类模板统一使用列表声明答案空间：
标签答案写为 `answer: [normal, congested, failed]`；实体答案写为
`answer: [node_id]`、`answer: [channel_id]` 或 `answer: [entity_id]`，表示返回相应类型的具体 ID。
模板和生成数据都不接受不确定答案标签；无法确定唯一答案的样本不会写入问题列表。

模板文件是 `schema_version: 1` 的 YAML。三类任务的 `templates` 每项包含唯一的
`id`、等义问法列表 `form` 和非空列表 `answer`。`form` 包含 1 至 5 条问法，每条使用相同的占位符。
生成器用第一条问法（`form[0]`）填入场景参数，将具体题目写入 JSONL 的 `question` 字段。
Runtime 直接加载 `form` 和回答格式，以空辅助知识开始，无需单独初始化知识库。
优化任务额外包含 `strategy`，其答案 ID 类型
必须与策略一致。三类模板 ID 分别使用 `TA`、`TP`、
`TO` 前缀，后接四位数字。问题生成器根据模板 ID 选择对应生成规则。

预测模板包含 `schema_version`、`question_type`、`events` 和 `templates`。
`events` 声明三类事件。每类事件分别询问流吞吐量、信道状态和流状态的变化，共 9 个模板。

| 事件 | 流吞吐量变化 | 信道状态变化 | 数据流状态变化 |
| --- | --- | --- | --- |
| 节点故障 | TP0001 | TP0002 | TP0003 |
| 信道故障 | TP0004 | TP0005 | TP0006 |
| 数据流需求变为 X Mbps | TP0007 | TP0008 | TP0009 |

状态题回答变化前后状态的转换，使用 `A_to_B`；状态相同时统一回答 `unchanged`，
沿用分析题按答案标签均分配额。信道状态题比较 `normal` 和 `saturated`。
同一模板、同一标签优先从不同场景出题；数量不足时，允许从同一场景的其他有效目标补足，
同一场景、模板和目标组合不重复出题。
数据流状态题比较正常与拥塞之间的转换，节点或信道故障还可使流从正常或拥塞变为断连。
各模板在 `answer` 中列出适用的变化和 `unchanged`。
事件实体和目标在原始 Twin 中需要有状态证据；目标在预测 Twin 中的事件后状态也必须能由
可观测属性推导且与标签一致。状态题可查询事件实体自身，也可查询其他对象。
吞吐量题比较同一目标流在变化前后的吞吐量，答案为 `increase/unchanged/decrease`。
相对原始吞吐量变化在 ±3% 以内（含边界）为 `unchanged`；原吞吐量为零时，仅新值仍为零
算不变。需求变化题的吞吐量目标必须是另一条流。
同类型的两个对象分别使用 `changed_data_flow_id` / `data_flow_id` 等占位符，避免覆盖 ID；
不同类型的对象直接使用 `node_id`、`channel_id`、`data_flow_id`。
吞吐量题保留方向配额；缺少测量或某方向候选不足时不补造标签。

优化模板文件的 `strategies` 声明 `routing_adjustment`、`channel_expansion` 和
`fault_repair` 三种策略。`routing_adjustment` 只修改指定转发节点面向指定目的节点的一个
路由表项，直接影响当前经过该转发节点的相关流；优化目标仍统计所有发往该目的节点的流。
每个优化模板通过自身的 `strategy` 字段声明所属策略。模板加载器要求
三种策略同时存在，并保证每个 TO 模板恰好属于一种已声明策略。生成问题时必须把候选下一跳、
候选扩容信道或候选修复实体直接列在问题中；候选不足两个、没有真实改善、指标证据不完整
或存在并列最优时无法确定唯一答案，因此跳过该样本。故障修复使用单独的双候选绝对指标
比较规则。
`TO0007/TO0008/TO0009` 使用 `fault_repair`，分别优化全网吞吐量、全网包加权平均延迟和
全网聚合丢包率。三个模板使用同一组两个单故障候选：只保留故障 B 的 Twin 表示修复 A，
只保留故障 A 的 Twin 表示修复 B。正常 context 只提供共同拓扑、路由和流量背景，不生成
双故障 Twin，也不引入第三个故障候选。
信道扩容的目标容量由 `options.channel_expansion_capacity_candidates_mbps` 配置为一组
离散 Mbps 数值。针对一个锚定节点，只从严格大于其全部候选信道当前容量的配置值中随机
选择一个，并将所有候选分别扩容到同一个目标容量；没有合格配置值时跳过该节点。
`channel_expansion_max_candidates` 限制一道 TO0001 中的候选信道数。
`routing_next_hop_max_candidates` 限制一道 TO0002 中的候选下一跳数量，
`routing_max_destination_flows` 限制被选目的节点的入流数量，控制聚合目标的推理范围。
`fault_repair_scenarios` 单独设置故障修复候选组数量；默认配置为 `300`，用于覆盖候选指标
并列或无法计算而不能生成问题的情况。
`scenarios_per_template` 设置扩容和路由两类优化动作在仿真前构造的候选组数；同一组信道扩容 Twin
供 TO0001/TO0003/TO0004 共用，同一组路由调整 Twin 供 TO0002/TO0005/TO0006 共用，
同一组故障修复 Twin 供 TO0007/TO0008/TO0009 共用，不会为每个指标重复仿真。实际问题数
仍由顶层 `questions_per_template` 限制。

吞吐量使用 `throughput_improvement_tolerance_mbps` 和 `winner_margin_mbps` 作为相对基准的
最小提升及第一名领先量。延迟使用 `delay_improvement_tolerance_ms` 和
`delay_winner_margin_ms`；聚合延迟按 `Σ(average_delay_ms × rx_packets) / Σrx_packets`
计算，零接收流不贡献接收包或延迟，但流集合整体必须至少收到一个包。延迟题通过
`delay_packet_loss_rate_tolerance` 限制候选相对基准的聚合丢包率增加，已发送但零接收流的
影响也会计入该丢包率，避免以丢弃更多流量换取表面上的低延迟。丢包率按固定流集合的
`Σlost_packets / Σtx_packets` 计算，使用
`packet_loss_rate_improvement_tolerance` 和 `packet_loss_rate_winner_margin` 过滤无真实改善
或并列最优的候选组。
故障修复不使用相对正常 context 的改善阈值，只使用对应的 `winner_margin` 判断两个候选是否
存在唯一最优。TO0008 还要求最低延迟候选的聚合丢包率不能比另一个修复候选高出
`delay_packet_loss_rate_tolerance`。

预测类的 `options.scenes_per_event` 使用一个正整数控制每类事件生成多少个场景；例如设置
为 `3` 时，每个拓扑最多生成 9 个预测场景。默认每类事件 `300` 个，每个拓扑最多
900 个场景，三个目标模板共享同类事件的 Twin。该区域还可配置
`load_change_multiplier_range` 倍率范围，以及优先选择事件相关目标的概率。三类事件独立抽取 origin。
同类事件优先使用派生次数较少的候选 origin。复用同一个 origin 时，故障可改选其他节点或信道，
需求变化可改选其他流或设置不同的 Mbps 值。
对于两个不同的数据流，共用同方向信道的流视为相关目标。
当前实现分析类、这 9 个预测模板，以及 TO0001 至 TO0009 九个优化模板的场景与问题生成。

## 常用选项

- `--threads <正整数>`：Twin 生成的工作线程数，默认 `1`；每个线程运行一个独立的 ns-3 进程。
- `--scale <倍数>` / `-s <倍数>`：仿真缩放倍数，默认 `5`，支持不小于 `1` 的有限数值；`1` 表示不缩放。三种 Twin 模式均支持。
- `--stop-time <秒>`：以绝对仿真时刻覆盖默认停止时刻；必须晚于应用启动时刻。
- `--progress-interval <秒>`：设置 ns-3 仿真进度报告间隔，`0` 表示关闭。
- `--no-build`：直接使用已有 ns-3 构建，跳过所有编译步骤。
- `--continue-on-error`：单个场景失败后继续处理其他场景。
- `--dry-run`：只打印将执行的 ns-3 命令。`twin -t prediction` 和
  `twin -t optimization` 会创建派生场景，因此不支持该选项。
- `--scene-root <路径>`：`twin`、`questions` 和 `split` 可用，用于切换拓扑目录；
  所有 `clean` 命令同样支持。`twin`、`questions` 和 `clean` 默认处理 `generated/` 下全部网络
  （全量或场景清理显式传入 `-c` 时按场景配置选择拓扑）；`split` 沿用
  配置中的目录（默认 `generated/Abilene`）。默认问题输出跟随所选目录，`split` 的
  数据集输出位置保持配置值。

`--scale` 会传给 ns-3 的 `scaleFactor`；直接运行 `TwinGenerate` 时默认值也为 `5`。
例如 `python main.py twin -t origin -s 5 --threads 4`。原始场景与用于比较的预测、优化
场景应使用相同的缩放倍数。
`scaleFactor` 会按相同比例缩小仿真中的信道容量、流量需求和队列包数。Twin 中的速率会
恢复到原网络口径，`queue_size_packets` 也仍表示原网络的队列容量；队列当前包数按队列
占用比例恢复。队列至少保留一个仿真包。

`twin -t prediction` 和 `twin -t optimization` 不支持 `--stop-time`。变更前后或不同候选
Twin 必须使用相同的场景仿真时长，才能直接比较吞吐量、丢包数和平均时延。

## 当前约定

- 运行时事件功能当前处于禁用状态。场景表示一个固定网络状态，ns-3 不会在仿真途中注入事件。
- `twin -t prediction` 构造变更前和变更后的独立场景；预测问题命令只比较已经生成的两个 Twin。
- `twin -t optimization` 为每个问题构造一个上下文场景和多个单动作候选场景；优化问题
  命令用候选场景计算标签，只把上下文 Twin 暴露给答题端。
- 每个场景生成一个 `scenes/<scene_id>.jsonl` Twin 和一个
  `input/<scene_id>/labels.jsonl` 标签文件。
- 场景生成和 ns-3 仿真均串行执行，避免同时运行多个大规模仿真任务。
