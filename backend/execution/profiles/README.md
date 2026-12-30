# Verification Profile Packs

Profile Pack 是宿主冻结的可执行验证定义。平台只认识 `browser` 和 `canonical` runner，不认识具体业务选择器、棋盘尺寸或函数名。

## 内置 Profile

| ID | Version | Runner | 归属 |
| --- | --- | --- | --- |
| `verification/browser-baseline` | `1.0.0` | `browser` | 通用静态 Web 基线 |
| `verification/node-test` | `1.0.0` | `command` | 固定 Node 测试命令、超时和输出限制 |
| `snake-core-v1` | `1.0.0` | `canonical` | 独立贪吃蛇案例 |
| `snake-web-v1` | `1.0.0` | `browser` | 独立贪吃蛇案例 |

案例定义只位于 `packs/cases/`。删除该目录后，平台核心、浏览器执行器、canonical 执行器和通用模板仍可工作；依赖案例的测试会明确跳过。

## 冻结与复用

- Profile `profile.json` 的原始字节决定 `manifest_hash`；
- `execution_profile_versions` 锁定首次登记的 ID/version/摘要，后续进程不能原地改写；
- 执行绑定保存规范化 Profile 定义，旧 Run 不因 Pack 目录删除或平台升级失效；
- 模板通过 `workflow.verification_profile_refs` 引用 `profile_id@version`；
- 显式选择的 Profile 与模板 Profile 合并，模板不能删除显式门禁。

额外宿主根可通过 `FLOWSTUDIO_PROFILE_ROOTS` 配置。
