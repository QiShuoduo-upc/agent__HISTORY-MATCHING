# 验证范围

本记录针对当前本地网页原型。运行输出不随源码发布，可使用下列命令在具备 OPM 的环境中重新生成。

## 自动化测试

```powershell
.venv\Scripts\python.exe -X utf8 -m pytest tests -q
```

已验证参数与单位校验、原模型保持、INCLUDE 路径边界、二进制汇总读取、运行去重、LangChain 工具调用、多轮参数继承、文件接口、观测增量合并、独立压力目标和参数搜索预算。DeepSeek 传输测试使用本地 HTTP 固定回复，验证适配器和错误处理。

## 真实 OPM 联调

先启动网页，再运行：

```powershell
.venv\Scripts\python.exe -X utf8 well_agent_web\verify_live.py
.venv\Scripts\python.exe -X utf8 well_agent_web\verify_incremental.py
```

已在 Windows + Ubuntu WSL 的 OPM Flow 环境中通过：

- Excel 生产记录转换井控并完成实际模拟；改变渗透率后井底压力相应变化。
- 包含文本 INCLUDE 的 ZIP 模型运行，源输入保持不变。
- 汇总 CSV 导出，以及 SMSPEC / UNSMRY 读取结果一致。
- 先拟合 0–90 天，再追加 105–180 天；保留 9 条旧记录并追加 4 条新记录，继承上一轮参数，计算旧时段、新时段及全部历史压力误差。
- 两轮拟合各执行 12 次真实候选计算，示例最佳渗透率倍率为 0.5。

增量样例的全历史压力 RMSE 约为 `3.23e-4 psi`。数据由同一个 SPE1 模型生成，接近零的误差只验证实现与数据的一致性，不代表真实油藏预测能力。

报告生成在 `well_agent_web/storage/verification.json` 和 `well_agent_web/storage/incremental_verification.json`；拟合报告位于 `storage/fits/<id>/`，每个实际计算的输入、命令、日志及结果位于 `storage/runs/<run_id>/`。

## 界面检查

已检查黑白聊天布局、历史恢复、文件附件、拟合前后及观测曲线、增量边界、误差显示、报告下载和刷新后拟合恢复。生产数据为模拟样例。

## 尚未验证

- 有效密钥下的 DeepSeek 在线理解、工具选择及结果解释。
- 网格与时间步收敛、完整质量守恒、真实油藏标定与预测精度。
- 任意工程 DATA 的自动历史拟合、多参数反演、EnKF / ES-MDA、RESTART 状态续算和后验不确定性。
