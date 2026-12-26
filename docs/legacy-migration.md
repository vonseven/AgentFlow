# 首版程序迁移映射与历史兼容说明

首版程序（提交 `8ce134d7da`）位于 `推演总控与审计/`，现已完整保留作只读对照，不再承担新场景扩展职责。

## 1. 九份原有资产迁移对照表

| 原文件（`推演总控与审计/`） | v2 迁移去向 | 处置方式 | 说明 |
|---|---|---|---|
| `06-推演检查.py` | `simlab/fsm.py` + `io_utils.py` + `adapters/workspace_git.py` + `adapters/workbench_v1.py` | 拆分重构 | 抽离通用状态机与双指纹，解除工作台路径、Git 与 `.md.md` 硬编码 |
| `独立审计.py` | `simlab/auditor.py` | 拆分重构 | 去掉 `choices=(1,2,3)`、`args.id in (1,2)` 与回执内嵌未来卡，升级四维裁决与自动汇总 |
| `部署推演包.py` | `simlab/linter.py` + `planner.py` + `fsm.py:init_run` | 拆分替换 | 改为声明式预检、持久化种子拓扑洗牌与单步按需发卡，消除导入即写副作用 |
| `场景库.py` | `scenarios/workbench_hewei`、`workbench_qingyu`、`workbench_chengming` | 外移为剧本包 | 公开任务与私有验收完全分离，消除管道分隔硬编码字符串 |
| `准备模拟材料.py` | 各剧本 `fixtures/`（按需外移，统一 UTF-8 LF） | 外移为夹具 | 通用核心不再依赖 `openpyxl` / `python-docx` |
| `底座原始基准.json` | `scenarios/_sut_profiles/workbench_v1_8607fbb.json` | 外移为被测档案 | 242 文件旧基线转为独立被测版本配置，新对象各自声明基线 |
| `核验环境.py` | `simlab/preflight.py` | 拆分重构 | 按剧本所需适配器动态只读探测，区分必需/可选/缺失 |
| `核对初始状态.py` | `simlab/preflight.py:verify_run_init` | 合并替换 | 解除固定三组、固定后缀与至少两项改稿假设 |
| `隔离验证.py` | `tests/test_t01_to_t14.py` + `tests/test_destructive.py` | 重构为独立回归集 | 全临时目录隔离，可随时重复运行，不依赖未建项的正式剧本 2 |

## 2. 历史现场只读核查（M0）

对历史已封存的三组推演现场，可使用以下命令只读解释（零修改、不导入旧脚本）：

```powershell
python -B -X utf8 -m simlab legacy inspect --control-dir D:\sim-archive\推演总控与审计
```

输出精确统计 3 个准备轮 + 42 个正式事件 = 45 轮有效封存、剧本 3 初跑 2 个被替代尝试及 9 组双端回执一致情况，并对旧版未采集字段（随机种子、宿主审计日志、Token、文本规范化摘要）统一标明 `历史未采集`。
