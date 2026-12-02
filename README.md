# 风拣 · 老风琴踏板气囊漏压隔段复核

风桥礼堂维护组三位技师使用 `踏风修复记录.csv` 交接老踏风琴。手记容易混淆前风箱、储风箱和封堵阀；短时泄压被当作正常波动，且旧测迹偶被误作复测。风拣记录实物隔段、测迹、实际补缝和后续保压验收。演示为合成台架数据。

## 启动

```bash
cp .env.example .env
docker compose up -d --build --wait
docker compose exec -T backend python -m scripts.seed_demo
docker compose port gateway 80
```

五服务是 Nginx 网关、FastAPI、Python worker、PostgreSQL 和 Redis。宿主端口见 `.env.example`。网关 `/health` 与 `/openapi.json` 可直接访问。通过 `/auth/login` 获取 JWT Bearer。领域模块见 `backend/domain/`，SQL 约束在 `backend/migrations/`。本地安装后端依赖，配置 `DATABASE_URL`、`REDIS_URL`、`PROJECT_ID` 和 `JWT_SECRET`，在 backend 分别运行 `uvicorn main:app`、`python -m core.queue_worker`。播种有一台风琴、两处分隔和 48 条合成参考；自然键幂等。MIT License。

| 角色示例 | 工作 |
|---|---|
| `admin / admin-wangxu-demo` | 录资产、参考段及独立保压验收 |
| `operator / operator-wangxu-demo` | 实物隔离、测迹录入、补缝 |
| `viewer / viewer-wangxu-demo` | 查询原始轨迹、模型和签收据 |

## 当班流程

1. 09:00 查 `ORGAN-WIND` 两级气囊；前级 `BELLOWS-FEED` 须用 `VALVE-W-1`。
2. 09:15 记录隔离凭证，再录八个等距压力点。
3. 09:20 用森林诊断漏压，错误封阀的观测不能写入。
4. 09:40 写修补接缝与实际维修凭证。
5. 10:15 重新采保压，旧序列即使用新编号仍会被拒。
6. 10:30 现场保压仍掉落时验证不签，并重新量取后复核。
7. 10:50 主管按同段、同阀和独立的后续测量签收。

模型以首压归一化，提取保压比例、线性斜率、最大单跳漏压及平均漂移，按 48 树随机森林分类。每类至少十二段；保存证据训练摘要。每只气囊另设实测保压底线。测迹阶段 `before`、`hold` 定义于 `isolations.py` 和迁移；最终通过由签收表派生。

## 参考批与撤回

参考测迹仍在补录，但某隔段**首次排队诊断**时即把当时的有效参考固化成该段的参考批（`reference_batches`）：之后补录的参考不进旧批，修前诊断与保压复测都在同一批上训练，保证同段可比。参考撤回只置 `recalled` 标记、不物理删除，使历史凭证仍可追溯。

- `POST /calibration-traces/{code}/recall`（admin）撤回标错参考。对引用它且**尚未签收**的隔段立即把其在档判分置为 `invalid`，原判分归档到 `leakage_finding_versions`，并按隔段把已送检测迹用同批剔除后的有效参考重新入队重算。
- 撤回与签收都先锁 `duct_isolations` 行：撤回先提交则签收因取不到有效判分而停签（409）；签收先提交则撤回跳过该段，已签凭证照旧可查。
- 重算按有效参考集的 `reference_digest` 去重：失效前排队的旧任务晚交时，其参考集与在档结果一致即直接返回，**不会覆盖**重算结果。
- 签收仍要求修前判分（重算后）为漏压、复测判分为达标且高于该气囊保压底线；参考被撤回导致任一类不足十二段时，重算失败并持续停签，直到参考重新凑齐。
- 辅助查询：`GET /isolations/{code}/reference-batch` 看该段当前有效参考与摘要，`GET /traces/{code}/finding/versions` 看判分版本史。

