# RailGo 车站数据离线流水线

本模块只读取中国铁路 12306 官方公开的“客运营业站站点”静态页面，用于课程设计的车站主数据初始化。它不访问登录、验证码、余票、订单或用户数据。

数据流：

```text
官方公开 HTML -> 原始快照/JSONL -> 清洗 CSV/拒绝 CSV -> 只读差异预览 -> MySQL 事务合并
```

## 1. 安装

需要 Python 3.11+、MySQL 8.x。

```bash
cd station-data
python -m venv .venv
```

Windows PowerShell：

```powershell
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
```

Linux/macOS：

```bash
source .venv/bin/activate
python -m pip install -e ".[dev]"
```

## 2. 低频抓取并保存原始快照

```bash
railgo-stations fetch
```

默认行为：

- 入口为 `https://kyfw.12306.cn/mormhweb/kyyyz/`；
- 单线程访问，请求间隔随机 1～2 秒；
- 连接/读取失败最多退避重试 3 次；
- HTML 原样保存在 `data/raw/snapshots/`；
- 页面 SHA-256、来源 URL、时间和错误写入 `manifest.json`；
- 解析后的原始行写入 `data/raw/stations_raw.jsonl`。

若已保存 HTML，后续清洗完全离线：

```bash
railgo-stations parse-snapshots \
  --snapshot-dir data/raw/snapshots \
  --output data/raw/stations_raw.jsonl
```

官网页面结构变化导致解析数为 0 时，停止导入并检查快照；不要清空正式表。

## 3. 清洗、校验和去重

```bash
railgo-stations clean
```

输出：

- `data/processed/stations_clean.csv`：可导入数据（UTF-8 BOM，Excel 可直接打开）；
- `data/processed/stations_rejected.csv`：被拒绝的行及原因；
- `data/processed/clean_report.json`：输入、输出、重复和拒绝数量。

清洗规则：

- Unicode NFKC 归一化，清除控制字符，合并空白；
- “规范站名 + 规范地址”生成稳定 `identity_key`；
- 官方页面无稳定代码时生成 `LOCAL-<12位哈希>`；
- 同一身份键保留字段更完整的记录；
- 用 `pypinyin` 生成全拼与首字母；
- 从地址尽力提取省、市、区县，无法可靠提取时留空；
- 服务范围统一为 0/1；非法电话留空；
- 空站名、空地址及超长字段进入拒绝文件。

## 4. 创建 MySQL 表

复制环境变量模板并修改：

```powershell
Copy-Item .env.example .env
railgo-stations schema --env-file .env
```

建表脚本位于 `sql/001_station_schema.sql`，包含：

- `station`：与你的 Spring Boot 后端字段完全一致的正式车站主表；
- `station_import_staging_v2`：按批次保留的导入暂存数据；
- `station_sync_log`：同步结果、数量和失败信息。

若后端已有 `station` 表，`CREATE TABLE IF NOT EXISTS` 不会覆盖它，只会补建
`station_import_staging_v2` 和 `station_sync_log`。工具以 `station_code` 为唯一键；
CSV 中的 `identity_key`、`station_category`、`phone` 仅作为离线追溯信息，
不会写入正式表。

`v2` 后缀用于兼容已经运行过 1.0.0 的数据库；旧版
`station_import_staging` 可继续保留，不需要删除。

## 5. 预览差异（只读）

```bash
railgo-stations preview --env-file .env
```

返回 `total/new/updated/unchanged`。该命令不会修改数据库。

`import` 命令未带 `--apply` 时也只预览：

```bash
railgo-stations import --env-file .env
```

## 6. 事务导入

确认清洗报告和差异数量后：

```bash
railgo-stations import --env-file .env --apply
```

导入过程先写批次日志，然后在事务中写暂存表并按 `station_code` 幂等合并正式表。任何异常都会回滚正式数据并把批次标记为 `FAILED`。

默认不会停用“本批次未出现”的历史车站。只有确认本次抓取是完整快照时才允许：

```bash
railgo-stations import --env-file .env --apply --deactivate-missing
```

该开关会把本批次未出现、且来源为 12306 的历史记录设为 `DISABLED`；
默认不执行这一操作。

## 7. 验证

```bash
pytest
```

导入后执行：

```sql
SELECT status, COUNT(*) FROM station GROUP BY status;
SELECT railway_bureau, COUNT(*) FROM station GROUP BY railway_bureau ORDER BY COUNT(*) DESC;
SELECT * FROM station_sync_log ORDER BY id DESC LIMIT 5;
SELECT id, station_code, name, pinyin, city, address
FROM station
WHERE normalized_name LIKE '济南%' OR pinyin LIKE 'jinan%' OR pinyin_initial LIKE 'jn%'
ORDER BY hot_score DESC, name;
```

## 8. 合规与演示说明

页面或系统中标注：

> 车站基础信息来源于中国铁路 12306 官方公开页面，仅用于数据库课程设计演示；抓取时间和来源页面以同步日志为准。

建议每学期或演示前人工更新一次，不设置高频定时任务。经纬度不由本模块推断，后续若通过地图服务补全，应另行记录来源并遵守服务条款。
