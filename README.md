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
