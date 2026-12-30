# macOS 实验工作台

独立入口复用智川云的 SKU 解析与创建页链接。默认入口只请求库存和机房信息。网页端只提醒，默认不开启租用接口。不会启动上游浏览器凭证导入或实例控制。关闭网页不会停止后台轮询。服务重启后默认停止轮询。

1. 在仓库外建立私人配置与计划目录。不要提交凭证、私人清单或输出。
2. 在本机终端执行以下命令，在系统提示时输入凭证。启动后访问 http://127.0.0.1:8921/ ，按需读取机房或点击开始监控。钥匙串条目只在这些操作时读取。需允许系统通知才能看到到货提醒。

       /usr/bin/security add-generic-password -U -s gpu-radar.gpuhome.cc -a workspace -w
       python3 -m radar.desk /path/to/workspace.json

3. 选择列出目标卡型的机房，或留空监控所有机房。卡型目录与可用库存分别查询。按单张卡、整机每小时价格、vCPU 与库存下限筛选。未提供卡数、价格或 CPU 的配置会被排除。目标型号默认取自配置，也可按单次监控指定。浏览器仅记住偏好设置。运行中请先停止再修改。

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
  "interval": 30,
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
- POST /api/rent 仅接受带 X-Radar-Key 的本机授权请求。请求包含 target、limit、cores、image，可指定机房列表 selected 和轮询间隔 interval。启动即授权按条件购买一台单卡按量实例，使用指定公共镜像、不额外扩盘。接口仅在存在本机密钥的独立模式下可用。
- 命中时重新检查库存、SKU 和报价。订单 API 无锁价字段，平台最终计费需自行核对。提交前写入持久记录。无论结果是否明确，最多尝试提交一次。结果未知时需要在平台核实。已存在的记录须在核对完成并明确授权新的一次租用后，才可使用 after 传入上一次记录 ID。
- 购买后需自行检查实例状态及计费。停止工作台不会关机或释放。重启服务不恢复此前的自动购买授权。
