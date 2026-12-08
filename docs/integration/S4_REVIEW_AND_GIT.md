# S4 评审门禁、实时验证与现有工程接入

## 评审和复审

- 静态与语义评审都保存报告。控制边 `pass` 只在评审通过时激活，`changes_required` 用于显式返工。直接指向普通节点的既有 `success` 边要求通过。已有工作流通过 `success` 将报告传给绑定该评审报告的 `Condition` 时，条件节点仍可根据两种结论分流。
- 待修改评审会阻止相关下游和跨阶段门禁。任选汇合也受门禁约束。运行结束时仍有待修改的评审，账本保留原报告，Run 记录 `REVIEW_CHANGES_REQUIRED`。调整工作流或输入后重新绑定。升级前只记录 `success` 的未完成评审也需要重新绑定。
- 工作流可在 `changes_required` 路线上配置一次复审。复审节点通过 `review_resolves` 引用原评审，沿用原检查项和输入端口，并绑定返工分支实际产生的同类型修订文件。复审通过后，下游按已冻结的数据绑定继续。仍引用被替换旧产物的节点会要求重新绑定。

## 实时验证进度

受控 Python Web 验证执行冻结用例和 HTTP 冒烟请求时，开发执行的活动流实时显示检查里程碑。输出条目关联同一次工具调用并可回放。最终验证仍以子进程退出后的报告和证据为准。可发布的输出限定为固定阶段名称和计数，进程原始标准错误不进入运行账本。升级前创建的 Python Web 构建绑定需使用新验证器重新绑定。

## 接入已有 Git 工程

1. 在服务启动环境中登记本机授权的仓库路径，并按常规配置 DeepSeek。建议使用专用的干净检出目录。

   ```powershell
   $env:FLOWSTUDIO_EXECUTION_GIT_REPOSITORIES = '{"sample":"D:/Projects/sample"}'
   ```

2. 在「开发执行」选择 DeepSeek、匹配源码的静态校验及显式工作流。在「现有 Git 源项目」选择登记名，在「Agent 输出路径绑定」填入节点、端口和仓库相对路径。API 绑定请求使用以下字段。

   ```json
   {
     "git_base": {
       "repository_id": "sample",
       "files": [{"node_id": "dev", "output_port": "patch", "path": "src/app.py"}]
     }
   }
   ```

3. 启动时重新核对 HEAD、索引与工作树。Agent 读取指定的已提交文件，在独立运行目录提交候选。经静态检查后，产物接口提供新文件及带原路径、提交号、内容摘要的补丁，原仓库可以继续独立使用。

当前支持常规 SHA-1 Git 检出的已跟踪 Python 或 JSON 文件，仓库的工作树和 Git 对象存储上限各为 64 MiB。单次绑定最多 16 个文件，每个文件的提交内容最多 8 KiB，一个路径只授权一个节点和端口。工作树改动、暂存改动、额外文件、链接和基线变化会触发明确错误。该模式的验收范围为静态检查和补丁验证。受控 Python Web 构建继续使用独立的交付配置。

如果 Windows 仅从全局配置继承换行转换，专用检出可用 `git clone --no-hardlinks --config core.autocrlf=false <仓库地址> <专用目录>` 创建。

## 验证

- [评审编译与复审回归](../../tests/test_workflow_compiler.py) · [评审接口回归](../../tests/test_workflow_execution_api.py) · [语义评审回归](../../tests/test_workflow_model_nodes.py)
- [子进程实时验证](../../tests/test_delivery_process_stream.py) · [交付回归](../../tests/test_native_delivery.py)
- [Git 基线与补丁回归](../../tests/test_git_base_execution.py)
