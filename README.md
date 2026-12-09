# 灰片对照工具（graycard）

支持测量单位切换的灰片（灰度卡）对照工具。同一枚灰片的两份仪器观测并排展示，
所有排序都在标定单位（光学密度 D）上计算，因此无论界面怎么切换显示单位，
可见排序都不会变化。

## 运行

```bash
pip install -r requirements.txt
python -m graycard.web.server --port 8000
# 浏览器打开 http://127.0.0.1:8000
```

测试与基准：

```bash
python -m pytest tests/ -q
python graycard/scripts/benchmark.py
```

## 领域模型

- 标定单位是光学密度 `D = -log10(R)`，与色阶级差成线性。
- 三种显示单位：`density`（D）、`reflect_pct`（反射率 %，对 D 非线性）、
  `raw_dn`（传感器码值，需要逐片仿射校准）。
- 每枚灰片有两份观测：一份密度直读（无需校准），一份传感器原始码值，
  通过该片自己的 `D = gain * dn + offset` 映射回密度。
- 排序只依赖换算回标定单位后的密度；同亮灰片按容差 `TIE_TOLERANCE_D = 0.012`
  合并为同一名次，组内保持自然编号顺序。

## 测试包内容

`graycard/core/fixtures.py` 确定性生成：

- 18 枚灰片，每枚两份观测（双单位），各自带标定参考区间。
- 16 个真实色阶级差，每档都有独立的参考区间；其中 G10/G11 是一对已知
  亮度完全相同的灰片，G11→G12 是跨越同亮对的 0.30 D 双档。
- 10 枚盲片、两个计量档：灵敏档在高亮处饱和，衰减档在低亮处掉线，
  中间区间两档都有读数。
- 两个校准批次 A/B：B 对每枚灰片施加独立的 offset 修正，同亮对共享同一
  修正以保持同亮；全量统一缩放（`GrayCardService.global_scale_rerank`）
  因为丢掉逐片 offset，会把同亮对错误排开。

## 关键验收点

- 两份观测换算回标定单位后，每对相邻色阶的级差都落在对应参考区间内，
  同亮对不会被判出显著差异。
- 盲片判定区分「可比」与「无法判序」：任一侧饱和即无法判序。
- 校准更新后只重新发布真正改变的取样条目和受影响名次，旧清单原样保留。
- 性能：固定 4 进程池处理 50 组、每组 1200 万像素的对样，实测约 3.2–3.8 秒，
  预算 6 秒。

## 放映机灰阶盲签模块

`graycard/core/blind_sign.py`（另有 `blind_signature.py`、`projector_blind.py`、
`projector.py` 三个兼容导入别名）实现换机座位排查与盲签验收工作流，纯标准库、
全部随机过程使用固定种子的本地 `random.Random`，结果可重复：

- **24 张公证盲签**：两台放映机 `PJ-01/PJ-02` × 12 个同名片头 `HD-01..HD-12`，
  每张票带 sha256 封印（`NotarizedTicket.verify_seal`），冻结机台/片头/签字级别。
- **搅乱重排核验**：`scramble_trial` 同时打乱试放顺序、匿名片头码 `HC-*`、
  机台码 `MC-*` 和四评审席位；`verify_trial` 经密封码表还原真实机台/片头后，
  通过清单的规范四元组与 `NotaryArchive.canonical_records()` 严格相等
  （100+ 种子压力测试全过）。
- **零差对照**：同一路投影复制的两路信号交叉盲评 200 场，`run_zero_diff_control`
  要求可辨级别均值差绝对值 `< 0.25` 级（默认种子实测 +0.015）。
- **偏暗方向探针**：对独立放映样注入恰好 +1 级暗移（每档高斯噪声 σ=0.002 D），
  24 次运行全部判为 `darker`，估测偏移均值约 1.00 级。
- **参照样回放**：`issue_reference_sample` 为每张票签发 `REF-NB-*`，
  `ReferenceGrayFilm.reproduced_level()` 必须等于签字的最后可辨级，
  并输出分层密度数据、SVG（红色标记签字档）与 PGM（384×48）。
- **交班对账**：`build_handover_scenario` 演示旧阶梯票 `LT-M01-OLD` 永久冻结
  `MB-M01-A` 测量批；机台在 `MB-M01-B` 仅把 L10 调暗一级（L10 与 L11 形成
  tie_introduced）；新资格窗只覆盖 L00–L09，L10/L11 挂起并归属旧票；
  高亮度校准段 `LT-HB-01` 用高亮 5 档仿射外推，在暗端曲率下误判 L09/L10/L11
  （+0.61/+0.80/+1.02 级，方向偏暗）；补入独立灰片 `GF-INDEP-01` 后，
  `reconcile_ladders` 输出两边排序差异、误判档与签票归属。
- **席位偏差**：`run_seat_bias_study` 用四席位平衡面板复现 SEAT-4 的 +1 级
   pick 偏移，`analyze_seat_bias` 标记越限席位并给出逐评级修正，修正后零失配。
- **并发取样 SLA**：`ReferenceSampleStore` 预热缓存 SVG/PGM，
  `SampleDispatcher` 用 Barrier 对齐 4 个厅线程；`four_hall_stress` 报告
  每请求延迟与 p95/max，预算 `SAMPLE_BUDGET_MS = 180`（本机实测进程内
  ~0.03 ms、HTTP 端到端 < 6 ms）。

命令行验收（退出码 0 表示八条契约全过）：

```bash
python graycard/scripts/blind_sign_check.py
```

HTTP 接口（随 `python -m graycard.web.server` 提供，前端「放映机盲签」页签）：

```
GET  /api/blind-sign/state          # 24 张盲签与常量
GET  /api/blind-sign/audit?seed=7   # 单次搅乱核验
GET  /api/blind-sign/stress?seeds=100
GET  /api/blind-sign/control?sessions=200&seed=
GET  /api/blind-sign/bias
GET  /api/blind-sign/seat-bias
GET  /api/blind-sign/reconcile
GET  /api/blind-sign/hall-stress?rounds=1&per_hall=4
POST /api/blind-sign/sample         # {"hall_id","machine_id","header_id"}
POST /api/blind-sign/audit          # {"seed": 7}
```

程序化入口：`from graycard.core.blind_sign import BlindSignBench`，
`BlindSignBench().acceptance_summary(scramble_seeds=100)` 返回
`{criteria, all_pass, metrics}`；`GrayCardService` 与 `GrayCardService.blind_sign`
已挂载同一门面。测试见 `tests/test_blind_sign.py`（73 项）。

## 目录

```
graycard/core/        单位换算、领域模型、确定性数据、服务层、图像管线、盲签模块
graycard/web/         标准库 HTTP 服务与原生 JS 前端（含放映机盲签页签）
graycard/scripts/     命令行基准与盲签验收脚本 blind_sign_check.py
tests/                123 项 pytest 测试（含 tests/test_blind_sign.py 73 项）
```
