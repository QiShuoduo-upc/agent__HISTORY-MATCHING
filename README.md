# 井数据 Agent · 历史拟合工作台

基于 **FastAPI + LangChain + DeepSeek + OPM Flow** 的本地网页 Agent。界面以黑白为主：左侧显示对话历史，中间进行对话和文件接入，右侧展示观测数据、模拟结果及拟合曲线。

拖入井生产数据后，可以运行真实数值模拟；追加新的观测片段后，可以继承上一轮参数，重新拟合全部历史。

## 当前功能

- 文件拖拽、文件夹和 ZIP 导入，表格字段与单位映射、多井选择。
- CSV、TSV、Excel 和 LAS 预览；DATA 及文本 INCLUDE 模型运行；SMSPEC / UNSMRY 汇总结果读取。
- 通过本机 OPM Flow 执行模拟，显示产油率、井底压力、累计产油量等曲线，导出结果和日志。
- DeepSeek + LangChain 工具调用，支持读取文件、提交模拟和历史拟合、查询任务结果。
- 对话历史及附件恢复；后台任务队列和进度事件。
- SPE1 单参数历史拟合，以及追加观测后的增量参数更新。

**当前拟合只调整全场渗透率倍率。** 产油率作为井控，独立井底压力作为拟合目标，其余物性固定。每个候选参数都会调用 OPM，从初始时刻重算全部历史；当前不包含 EnKF、ES-MDA、RESTART 状态续算或多参数地质反演。

没有 DeepSeek 密钥时，文件导入、绘图、按钮操作和数值模拟仍可使用；自由自然语言对话需要有效密钥。

## 安装与启动

当前启动脚本面向 **Windows + Ubuntu WSL**，需要 Python 3.12，以及 WSL 中可运行的 OPM Flow。OPM 安装请参考 [OPM 官方网站](https://opm-project.org/)。

在 PowerShell 中执行：

```powershell
git clone https://github.com/QiShuoduo-upc/agent__HISTORY-MATCHING.git
cd agent__HISTORY-MATCHING
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r well_agent_web\requirements.txt
.venv\Scripts\python.exe -X utf8 cli.py --check
```

如果 WSL 发行版名称或 Flow 路径不同，可复制 `.env.example` 为 `.env`，设置 `OPM_WSL_DISTRIBUTION` 和 `OPM_FLOW_EXECUTABLE`。不要将真实密钥提交到仓库。

双击根目录的 **`启动井数据工作台.cmd`**，打开 [本地网页](http://127.0.0.1:8848/)。重复启动会复用本项目的服务。关闭浏览器不会停止后台进程；完成任务后可双击 `停止井数据工作台.cmd`。

也可以在项目根目录手动启动：

```powershell
.venv\Scripts\python.exe -X utf8 -m uvicorn well_agent_web.server:app --host 127.0.0.1 --port 8848
```

DeepSeek 密钥在网页右上角“模型设置”中填写。网页连接密钥只保存在进程内存中，服务重启后需要重新填写。启用在线对话后，对话和工具所需的文件元数据、任务结果可能发送给 DeepSeek。

## 测试一次增量历史拟合

1. 新建对话，拖入 `SPE1_测试井数据_90天.csv`。
2. 点击右侧“历史拟合”，确认井名与参数搜索范围，开始拟合。
3. 完成后在同一对话点击“追加数据”，选择 `SPE1_新增井数据_105至180天.csv`。
4. 确认以刚才的拟合数据为历史，开始增量拟合。
5. 查看观测、更新前、拟合后三条曲线，以及旧时段、新增时段和全历史的压力 RMSE；可下载报告、合并数据与结果。

新增数据沿用原始时间起点，例如第 105、120、150、180 天，不能重新从第 0 天计时。程序保留全部旧观测，检查井名与单位，去除一致的重复记录，拒绝冲突的历史记录，并保存新的合并版本。

两份示例来自公开 SPE1 的**模拟结果，不是真实油田观测**，使用相同的渗透率倍率 0.5 生成。因此增量更新后参数保持 0.5 是正常结果。

```mermaid
flowchart LR
    A[导入原始观测] --> B[校验时间、井名与单位]
    B --> C[生成井控与候选渗透率]
    C --> D[调用 OPM 计算全部历史]
    D --> E[计算井底压力误差]
    E --> F[保存最佳参数与曲线]
    F --> G[追加新观测，合并旧历史]
    G --> C
```

## 数据格式与适用范围

最小生产表格示例：

```csv
time_days,well_name,oil_rate_stb_day,bhp_psi
0,SPE1-PROD,20000,3000
30,SPE1-PROD,18000,2500
60,SPE1-PROD,15000,2000
90,SPE1-PROD,12000,1800
```

该片段只说明字段格式。时间、产率和压力单位也可在导入后映射；支持明确的 m³/天或 STB/天，以及 psia、bar、MPa。历史拟合需要产油率和独立井底压力；第 0 天压力不参与误差。

生产表格会映射到公开 SPE1 储层的 PROD 井；网格、PVT 和相渗沿用示例。生产数据本身不能确定真实地质模型。已有 DATA 模型可用于正演模拟，目前的自动历史拟合仅适用于 SPE1 模板。

完整格式支持、限制与界面使用见 [网页工作台说明](well_agent_web/README.md)。EGRID、UNRST、INIT 等目前只保存为附件，尚未接入三维场解析。

## 验证

```powershell
# 单元及接口测试，不需要在线 DeepSeek 密钥
.venv\Scripts\python.exe -X utf8 -m pytest tests -q

# OPM 独立试跑，不调用 DeepSeek
.venv\Scripts\python.exe -X utf8 cli.py --demo --days 90

# 以下命令需要网页服务已启动，会实际调用 OPM
.venv\Scripts\python.exe -X utf8 well_agent_web\verify_live.py
.venv\Scripts\python.exe -X utf8 well_agent_web\verify_incremental.py
```

验证范围和结果说明见 [VERIFICATION.md](VERIFICATION.md)。尚未完成有效密钥下的 DeepSeek 在线验收，也未验证真实油藏预测精度。

## 代码结构

| 路径 | 作用 |
| --- | --- |
| `well_agent_web/server.py` | 文件接口、任务队列、事件流和设置 |
| `well_agent_web/chat.py` | DeepSeek / LangChain 与本地命令入口 |
| `well_agent_web/data_io.py` | 文件解析、字段及单位映射 |
| `well_agent_web/simulation.py` | 生产记录转 OPM 井控 |
| `well_agent_web/history_fit.py` | 观测合并、压力目标函数和参数搜索 |
| `well_agent_web/fit_api.py` | 拟合任务、数据版本与结果导出接口 |
| `well_agent_web/static/` | 黑白网页界面和 SVG 曲线 |
| `opm_agent/` | 模型准备、OPM 调用与二进制汇总读取 |
| `examples/` | 公开 SPE1 输入及来源说明 |
| `tests/` | 单元及接口测试 |
| `cli.py` | 命令行环境检查、试跑和对话 |
| `desktop_integration/` | 早期桌面桥接源码，网页运行无需安装 |

本地上传、聊天与网页任务数据位于 `well_agent_web/storage/`，命令行输出位于 `outputs/`。这些目录和虚拟环境、密钥文件均不进入 Git 仓库。

SPE1 数据的来源与许可证见 [examples/SOURCE.md](examples/SOURCE.md)，原始数据文件头中的许可声明保持不变。
