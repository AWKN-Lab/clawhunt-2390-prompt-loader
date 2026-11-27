# ClawHunt #2390 样品仓：运营辅助提示词模板加载器

任务编码：【S5-OPS-003】会员空间平台 · 运营辅助提示词模板加载器：版本化、变量声明与严格渲染。

本仓实现提示词模板的存放与渲染样品：版本化模板文件、YAML 头部变量声明、加载时校验、Jinja2 沙箱严格渲染、用户变量分隔块与 max_len 截断、两个共享片段。只用虚构测试数据，不含真实个人信息、企业信息与客户名称。

## 目录

- `prompts/ops/ops_welcome/v1.md`、`v2.md`：示例模板（1 个示例模板，两个版本，v2 在 v1 之后单调递增）
- `prompts/partials/brand_voice.md`：共享片段，语气专业克制、称呼「会员企业」、不用极限词
- `prompts/partials/safety_rules.md`：共享片段，不编造数据、嘉宾与机构；AI 不计算金额；不确定处写「待确认」；输出只作为草稿进入复核队列，不得直接对外发送
- `src/loader.py`：加载器与渲染器（`Loader.load` / `Loader.render`）
- `tests/test_loader.py`：31 个 pytest 测试，覆盖 4 条验收标准与 M7–M9、M11–M12
- `scripts/mutation_check.py`：变异自证，12 个变异全部被测试抓住
- `setup.sh`：一键复跑（pytest + 变异自证 + MANIFEST 核验），输出 `SELFTEST: PASS`
- `evidence/`：原始运行日志

## 运行

```bash
bash setup.sh
```

需要 Python 3.11+；如本机缺少 pytest、jinja2、pyyaml，脚本会自动建 `.venv` 并安装 `requirements.txt`。

## 模板编写规范

模板文件路径为 `prompts/ops/<template_id>/v<version>.md`，文件以 `---` 包裹的 YAML 头部开头：

```yaml
template_id: ops_welcome
version: 1
feature_code: ops_welcome
schema_id: ops-welcome-v1
variables:
  - name: member_name
    type: string
    required: true
    max_len: 20
  - name: event_name
    type: string
    required: true
    max_len: 30
  - name: note
    type: string
    required: false
    max_len: 100
partials:
  - brand_voice
  - safety_rules
```

正文用 Jinja2 `SandboxedEnvironment` 加 `StrictUndefined` 渲染，输出 `[system, user]` 两条消息。

加载时校验（任一项不通过即报错）：

1. YAML 头部须含 `template_id`、`version`、`feature_code`、`schema_id`、`variables`
2. 目录名须等于 `template_id`，文件名 `v<version>.md` 须与头部 `version` 一致
3. `feature_code` 须属于已登记的运营辅助功能（`ops_welcome`、`ops_event_notice`、`ops_meeting_summary`）
4. 同一 `template_id` 版本号单调递增，加载旧版本报错；版本校验以磁盘目录扫描为准（M8）：每次加载时扫描 `prompts/ops/<template_id>/` 下的 `v<数字>.md`，取最大版本号作磁盘最高版本，低于它的版本加载即报错，重启换新 `Loader` 实例后仍生效；校验范围是同一 `template_id` 的磁盘版本。目录扫描按数值排序（v10 排在 v2 后面，不按字典序）。版本扫描绑定 Loader 根目录下的规范模板路径（M12）：load() 不用调用方传入路径的父目录扫描，把旧模板复制到另一同名目录也不能绕过检查
5. 正文使用的变量须全部在头部声明，未声明变量报错并指出变量名；声明的变量须都被正文使用
6. 变量 `type` 只支持 `string` / `integer`，`max_len` 须为正整数
7. 共享片段名称须合法（M9）：只允许字母、数字、下划线、连字符，含 `..`、`/`、`\` 或绝对路径的名称在加载时即报错；实际读取路径解析后须落在 `prompts/partials/` 目录内，符号链接指向目录外同样在渲染时报错

渲染时规则：

- 缺少必填变量时抛出明确异常并指出变量名；可选变量缺失时按空字符串渲染
- 用户提供的变量值一律包在 `<<<INPUT 名称>>>` 与 `<<<END>>>` 分隔块中；长度按原始输入计算，先按 `max_len` 截断原始值、再转义截断后的值（M11：值里的分隔符标记 `<<<` 写成 `<< <`，值中自带的 `<<<END>>>` 与 `<<<INPUT ...>>>` 无法闭合或开启分隔块；转义展开不计入 max_len，原始输入未超 max_len 时不截断），并在返回结果的 `truncations` 中记录原始长度与截断后原始长度
- system 消息恒含 `safety_rules` 片段全文，再加头部声明的其他共享片段；user 消息为模板正文渲染结果

## 验收标准对照

1. 正文使用了未声明变量的模板在加载时报错并指出变量名（单元测试）：`test_undeclared_variable_names_it`
2. 缺少必填变量时渲染抛出明确异常（单元测试）：`test_missing_required_variable_names_it`
3. 超过 `max_len` 的输入被截断且渲染结果中位于分隔块内（单元测试）：`test_over_max_len_truncated_inside_delimiter_block`
4. 渲染后的 system 消息包含 safety_rules 片段全文（单元测试）：`test_system_contains_safety_rules_full_text`

## 接线点（生产集成时替换）

- `REGISTERED_FEATURES`（`src/loader.py`）目前为本样品内置的 3 个已登记功能，生产接线时改为从运营辅助功能登记表读取
- 示例模板与变量全部虚构，生产模板按核心团队提供的真实模板清单替换，变量声明口径不变
- 本样品为纯内存加载与渲染，未接 FastAPI、PostgreSQL、Redis；生产接线时在服务层调用 `Loader`，模板文件落盘路径与本仓一致
