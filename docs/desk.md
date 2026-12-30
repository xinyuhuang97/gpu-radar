# macOS 实验工作台

本机后台进程通过 Orca CLI 在独立的智川云算力市场标签中读取官网显示的库存和报价。登录由官网管理。该入口无需填写 Token。关闭本地面板或聊天不会停止盯卡。请保持 Mac 唤醒、联网及 Orca 运行。重启服务后需重新启动监控。

1. 在仓库外建立私人配置与计划目录。不要提交凭证、私人清单或输出。
2. 在终端执行以下命令，先在 Orca 内登录智川云，再启动工作台。如有多个工作区，可通过 GPU_RADAR_WORKTREE 指定 Orca 工作树，默认使用当前工作树。

       python3 -m radar.orca_market
       python3 -m radar.desk /path/to/workspace.json

3. 访问 http://127.0.0.1:8921/ ，选择目标机房或留空查询全部。网页端启动仅提醒。官网提供每种单卡配置能否创建的信息，未显示空闲节点总数。价格、CPU 或卡数不明的配置会被排除。登录过期后需重新登录再启动。授权 macOS 通知可收到到货或订单提醒。

## 最小离线示例

在配置文件同级的 plan 目录下创建 tasks.csv，内容为两行 id 和 1。执行下方命令创建清单。复制最后输出的 64 位指纹到配置文件。

    cd plan
    shasum -a 256 tasks.csv > SHA256SUMS.txt
    shasum -a 256 SHA256SUMS.txt

示例 workspace.json

```json
{
  "title": "Demo",
  "target": "RTX 5090",
  "max_hourly": 3.00,
  "min_vcpu": 8,
  "interval": 5,
  "hours": [2, 4],
  "plan_dir": "plan",
  "plan_manifest_sha256": "REPLACE_WITH_MANIFEST_DIGEST",
  "result_glob": "runs/run_*",
  "stages": [
    {"label":"求解", "device":"CPU", "plan":"tasks.csv", "keys":["id"], "count":1, "ledger":"progress.csv"}
  ]
}
```

一个结果目录对应一个批次。runs/run_1/progress.csv 包含表头 id,status,reason 和一条 1,done, 记录。status 可以是 done、skipped 或 error，后两种需要 reason。额外列可保留。阶段可加 where 对计划按等值筛选，键字段对应筛选后的唯一记录。

在源结果目录生成覆盖全部常规文件的 SHA256SUMS.txt，使用相对路径，排除清单自身，不接受软链接。同步后点击校验本地副本，或使用 CLI。此检查仅验证计划键覆盖和副本完整性。含跳过或错误时 CLI 返回 2。原始结果及业务逻辑应独立复核。

    python3 -m radar.workflow /path/to/workspace.json --run run_1 --verify
    python3 -m unittest discover -s tests

## 可选的本机租用接口

仅在需要本机客户端代为购买时，启动工作台时增加 --rental-dir 参数并指定当前用户独享的持久目录。目录中的 control.key 用于本机请求授权，不可公开、上传或放入网页。此功能涉及真实计费。

- GET /api/watch 查询状态。POST /api/check 只查询一次。POST /api/start 仅提醒。POST /api/stop 可取消未提交的监控，不能撤单。
- POST /api/rent 仅接受带 X-Radar-Key 的本机授权请求。请求包含 target、limit、cores、image，可指定机房列表 selected 和轮询间隔 interval。启动即授权按条件购买一台单卡按量实例，仅支持 image=11 对应的 PyTorch 2.8.0 CUDA 12.8 基础镜像、不额外扩盘。接口仅在存在本机密钥的独立模式下可用。
- 命中时进入配置页，点击创建并开机前再检查单卡、按量、型号、机房、CPU、内存、免费数据盘、镜像、SKU 和报价。网页报价不能锁定最终价格，平台最终计费需自行核对。提交前写入持久记录。无论结果是否明确，最多尝试提交一次。出现额外弹窗或结果未知时需要在平台核实。已存在的记录须在核对完成并明确授权新的一次租用后，才可使用 after 传入上一次记录 ID。
- 购买后需自行检查实例状态及计费。停止工作台不会关机或释放。重启服务不恢复此前的自动购买授权。
