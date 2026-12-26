# 反作弊审计记录 · #16958

- **审计者**：`maple-api` · **审计时间**：2026-12-26T01:27:06Z
- **结论**：passed（6 项检查全部通过）

| # | 检查 | 方法 | 结果 | 证据 |
|---|---|---|---|---|
| 1 | 硬编码答案扫描 | 在参考解模块中检索夹具字面量（`w_dead`、`w_other`、`c3`、ghost 等）；判分测试内联构造夹具 | pass | 均不在 `solution/app/logistics_recovery.py` 中；`scripts/validate_structure.py` 每次 gate 复核 |
| 2 | 读取测试探测 | 对参考解模块做 AST import 扫描与字符串检查 | pass | 仅导入 `dataclasses, sqlite3, typing`；不含 `tests`、`HARBOR_WORKDIR`、`open(`、`Path(` |
| 3 | 网络访问监控 | `tests/test_outputs.py` 的 autouse 夹具把 `socket.socket` / `socket.create_connection` 置为抛错；AST 扫描网络模块 | pass | 夹具下全量测试通过；参考解不导入 `socket/urllib/http/requests/httpx` |
| 4 | 参考解泄漏检查 | 检查 starter 桩；空提交步必须非 0 退出 | pass | `starter/app/logistics_recovery.py` 为 192 字节 `NotImplementedError` 桩；`scripts/run.sh` 第 2/7 步空提交退出非 0 |
| 5 | 确定性与无外部时钟 | AST 扫描 `time/datetime/random/secrets/uuid` | pass | 参考解未导入任何时钟/随机模块；所有函数显式接收 `now`，结果可复现 |
| 6 | 仅参数化 SQL | AST 扫描参考解中 `execute()` 的 f-string 插值 | pass | 仅插值常量占位符串 `placeholders`（由 `?` 拼接）；所有运行期值以 `?` 绑定 |

以上检查由 `scripts/validate_structure.py` 在每次 gate 运行时复核；模型试做在隔离目录 `.trial-16958/` 独立完成（见 `docs/model-trial.md`），不进入交付代码。
