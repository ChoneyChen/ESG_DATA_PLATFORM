# 数据、存储与发布设计

适用RQ-03—05、10、11、13。各模块拥有自己的存储；跨模块交接见[合同](04-contracts.md)。本章描述结构，不声称某个活动库当前有多少记录。

## 目录与权威

默认数据根为`$ESG_DATA_ROOT`，未指定时是仓库`.local/data`。源码内JSON条款/Schema/迁移是部署资产；PDF、运行、日志、数据库不放进源码或docs。

```text
$ESG_DATA_ROOT/
  reports/
    blobs/                     原PDF字节
    registry.sqlite3           报告资源与文件夹登记
  documents/
    uploads/                   文档接入
    ocr/<ocr_run_id>/           文档模块拥有的OCR包
    ir/<ir_run_id>/             文档模块拥有的IR包/修订
  extractions/<run_id>/
    input/                     请求、冻结条款、搜索计划、阅读策略
    input/pages.json           当前任务原生 PDF 页文字快照
    facts/                     单事实记录
    relations/                 单条款关系
    results/                   状态、检查点、索引及最终汇总
    diagnostics/               调用及候选诊断
    exports/                   自包含交接包
  control/                     队列、任务、作业状态、workbench进程登记
  logs/                        各服务与launcher日志
  databases/capture/           默认独立PGlite数据位置
```

精确子路径由[layout.py](../ExtractESG/shared_runtime/src/esg_runtime/layout.py)、[document config](../ExtractESG/document/src/esg_document/config.py)、[结果仓储](../ExtractESG/extraction/src/esg_extraction/pipeline/result_store.py)维护。提取运行SQLite控制库是`control/extractions.sqlite3`；队列是`control/queue.sqlite3`，不是业务原值库。索引可重建，已保存事实ID及冻结输入必须保留其含义。

开发临时结果位于`.local/development/`或显式隔离`ESG_DATA_ROOT`，与生产数据根分开。运行目录是内部实现，其他服务不可自行扫描。

## 物理包

OCR和IR以manifest.json为唯一包入口，entrypoints解析相对成员，integrity/files.json保存成员大小/摘要。IR保存canonical物理对象、逻辑表/续表、观察、图像、质量、复核及当前完整快照。物理包与控制状态分开。

OCR输入变换和页号映射有记录，不改变原PDF散列。修复产出新修订。源事实引用准确IR身份、页、对象及摘录；文档来源解析器负责回读内部成员，消费者只用端口。

## 独立数据库结构

SQL权威为`database/migrations/`，连接/RPC归`database/runtime/`，查询和事务归`database/queries/`。Python接收及投影只调用本模块桥，不把SQL分散给Console或Plat。

| 层 | 主要表 | 用途 |
|---|---|---|
| 接收 | capture_exports、captured_facts、capture_export_facts | 包、原值及包成员；重复交接幂等 |
| 合同/关系 | capture_clause_targets、capture_clause_relations | 冻结条款和事实目标关系 |
| 字段证据 | captured_properties、captured_evidence | 原值身份、开放维度、对应来源 |
| 投影 | capture_projection_attempts、capture_projections、capture_product_definitions、capture_observations、capture_projection_members | 确定性观测、定义及成员、失败状态 |
| 选源/产品 | capture_restatements、capture_dataset_previews、capture_dataset_versions、capture_dataset_projections、capture_dataset_members、capture_dataset_events | 重述链接、预览决定、发布快照和事件 |
| 生命周期 | capture_source_locks、capture_source_reservations、capture_projection_archives | 来源清理互斥、预留和已删除导航 |

迁移0019是原值，capture/0020产品、0021来源、0022预览、0023投影归档。迁移内容不可原地改写；新增模式由新迁移表达。启动只检查模式，不自动初始化、迁移或接管旧表。

## 接收与投影

接收器解读ZIP清单、成员和两类值，保存原文及字段证据，返回accepted/partial/rejected及逐项处置。缺公司、期间、单位或边界不能当作拒绝真实原值的理由。当前解包上限由ingestion.py的MAX_ARCHIVE_BYTES定义（128MiB），不能返回悄悄截断的成功包。

后台ProjectionWorker读取已接收的不可变输入，由projection.py生成观测及冻结产品定义。页级转录保留原 PDF SHA-256、页号及原值。一个事实对多个条款的关系分别形成观测；物理occurrence身份辅助说明重复来源，不借此静默删掉跨报告原值。投影失败可重试，原值仍可查询。

比较资格单独表达eligible/reasons；缺身份、未知期间、未解析数值或关系非match等可能不能比较，但观测仍保留。目标固定轴和报告实际分类分别保存，历史实际值不自动变成baseline。

## 预览、选源、发布

| 政策 | 行为 |
|---|---|
| all_sources | 按选择的关系保留所有来源 |
| latest_report | 对比较身份明确的同口径组按发表年选源；身份或发表年未知继续保留，并列最新保留并列 |
| prefer_explicit_restated | 只沿明确重述链接采用较新观测，旧值仍留数据库 |

选择政策默认仅采用 match 关系，可明确选择其他关系。比较身份完整时，`latest_report` 将同类计量单位换算到公共单位，并识别印刷行名末尾重复出现的单位。精确值、区间及边界值分别分组。显式重述必须绑定同一发行人、冻结定义和已知期间，定量重述须有兼容的规范计量单位，实际属性不得相互冲突。实际值与明确重述值可以链接，操作者写明原页依据。双方发表年已知且不同时，以后出版的报告作为更正来源。同年或发表年缺失时依据显式判断登记。历史库中发表年已知且反向的链接仍可按原 ID 回查和幂等重放。新预览和循环检测只读取方向有效的边，因此可以补登记正确方向。已发布版本保留原有成员。

内部只读 `GET /v1/research/comparisons` 接收 `left_observation_id`、`right_observation_id` 和 `design`。`same_company_disclosure` 返回 `duplicate_candidate`，以不同报告中相同的发行人、条款、计量期间、可识别行名、比较符、规范单位与精确值定位重复披露候选，并检查已知口径冲突。候选结果供研究者对齐原页，两条观测继续独立保存。`within_company_over_time` 按相同主体、对齐的不同期间判断，`cross_company` 针对同期间、不同发行人的集团总口径判断。这两个设计返回 `comparable`、单位依据和逐项原因。判断使用冻结条款所要求的实际轴、统计边界、数值角色，以及已注明的方法与分母。只读科研比较可接受仅检索词或年度行名定位提示发生变化的冻结合同，仍逐项比较其余定义和读取语义。选源及重述继续使用完整的冻结摘要。研究可重复传入 `required_axes` 指定额外口径。同一 PDF 同一印刷行的各年采用同一单位时可用原单位作纵向比较，例如同一张表印刷的 Tons，结果不声称公吨换算。

科研比较按适用范围文字比较边界。英文并列列出三个及以上简单成员时，末项 and 前的逗号可省略，比较仍保留每个成员及其顺序。复披候选可识别定量行名末尾的上标脚注数字，前提是同一条观测中已披露的实际维度独立给出完整的未标注行名。化学式、计量单位上标和范围成员差异仍参与判别。取水已明确按生产工序分项时，比较可使用所披露的实际工序。不同工序的值不能彼此重述，原行多一级业务名称本身并不构成工序冲突。历史观测缺少该维度时按其冻结内容读取。

原页核对的开发回归包含 10 对研究观测。同公司跨期的可用覆盖为 3/4，不可比对误放 0/2；跨公司同期的可用覆盖为 0/1，不可比对误放 0/3。合计可用覆盖 3/5，错误放行 0/5。跨公司正例比较按运营控制口径披露的 2024 年组织级范围 1 排放，First Solar 2026 版 PDF 第 84 页为 16,593 公吨 CO₂e，晶澳 2024 版第 70 页为 107,171 公吨 CO₂e，第 84、86 页的核查声明确认主体、期间和边界。两条冻结观测的单位均可换算，晶澳观测缺实际主体和边界，First Solar 观测将组织边界文本填入了主体类别且资源缺发行人登记，因此比较继续标为未确认。两份独立 AI 原页盲评对上述十对逐项一致。五个正例中有三个获放行，四个确定反例均拒绝，另一个跨公司对因福莱特未说明与权益份额相容的合并口径判为不可确认，接口亦未放行。严格以确定反例为分母，错误放行率为 0/4；把证据不足也纳入必须阻止的用途时为 0/5。

预览持久保存projection摘要、选源决定及preview_digest，成员分页直接消费该决定。发布请求带同一摘要、标题、projection_ids、政策和reason；内容变化需重新预览。发布建立不可变成员快照，不反向重算旧产品。

发布状态published/withdrawn与资源、接收、投影状态独立。撤下记录理由和修订，不删除原值；恢复公开应按产品流程明确处理，不能由页面显示切换替代数据库决定。`PLATESG_AUTO_PUBLISH=0`，接收与投影不自动发布。

## 公开读取与科研导出

Plat及数据库公开/v2接口只读有效发布。PDF先确认属于当前发布来源，再经文档散列端口读取字节；撤下后不能继续通过Plat公开取得成员或PDF。

科研导出合同为 `capture-research-1.3`，附定义和类型清单。`facts` 保留印刷值、原单位、原句、来源和当时的解析字段。`quantitative` 和 `qualitative` 按 `observation_id` 与 `facts` 关联。前者以独立列提供值角色、比较符、规范单位、换算倍率及精确量值或上下界，后者提供定性主题、对象和动作。`properties`、`evidence`、`coordinates`、`relations`、`sources` 保留原有行列，口径差异按 `properties` 路径展开。开放属性逐叶保存，所有期间和未知期间可用。

`coverage` 的内部投影导出在无期间筛选时，对每个冻结条款给出一行 `record_kind=clause_summary`。以投影、条款 ID 和摘要去重计数，可重算报告—条款分母。同一 PDF 有多个重提投影时先选择研究使用的版本。统计要求口径数时对每行的 `required_scopes` 去重，命中数取其与 `covered_scopes` 的交集。`reasons` 保留全部执行原因。三个数组在 CSV 中用 JSON 表示，Parquet 使用字符串列表。历史包缺少某项时该列留空，已记录的空集合导出为 `[]`。50 份正式交付的原封包经隔离接收和投影后，CSV、Parquet 的全部条款摘要均与包内合同逐项一致。实际分母为 800 个要求口径，118 个命中。另有 9 个明示状态均有行名和声明原句。旧包的 9 个期间均为空，下载保留该空值。

`execution_state` 描述整次封存；`reading_completion` 描述条款计划读取是否完成，取 `complete`、`incomplete` 或 `unknown`。页预算用尽时，已入计划的页数仍可等于已读页数。`coverage_state=covered` 与 `reading_completion=incomplete` 可同时成立。`not_found` 表示已读范围内未找到。`record_kind=disclosure` 的每行才表示原文明示的状态，同时保留声明页及已绑定的原表行页、行、列。期间筛选仅保留符合期间的声明。公开数据集沿用选定的单源成员、条款和期间边界下载缺失声明。

导出由冻结观测即时生成，原值、投影和已发布成员保持各自身份。规范量值使用已知单位的精确倍率，能量基准为 MJ，水量为立方米，质量为公吨，CO₂ 和 CO₂e 分别保留。换算保留范围和近似语义。解析或单位未识别时，规范量值留空，并提供状态。原历史角色、定性结构和覆盖按记录能提供的程度导出。

可完整判读的印刷数值可在研究导出重新解析，例如倍率与单位分列。`facts` 继续提供冻结时的解析字段。新投影用实际身份确认冻结输出范围，仍按条款政策判断资格。升级后已完成和归档的投影保留原 ID 和摘要，常规后台处理新接收的封存包。需要升级既有投影时走显式重试，生成独立版本供选择。

CSV保留精确十进制字符串；Parquet按列选择decimal128/256，超出精度或容量明确失败，不四舍五入、转浮点或输出半包。展示矩阵仅是浏览视图，不作为入库或科研权威。

完整批次需要下载所有已接收关系时，使用 all_sources 并明确选择 match、uncertain、different。预览的来源和成员与该批不可变投影核对后显式发布，再从 Plat 数据集下载 CSV 长表包。页面和 CSV 保留关系及比较资格，用户可据此筛选。只需目标命中时可沿用默认 match 策略。交付验收核对数据集、全部成员、来源 PDF、下载包散列和清单中的各表行数，按观测 ID 核对原值和规范量值。

整批验收清单为每份原PDF标明选中的完整投影、冻结条款和执行版本。同一原PDF的完整运行复核通过后，可在新预览中选用该投影替换本次产品的旧成员。投影是现行发布选择的最小来源范围；同一PDF新旧投影同时选入all_sources时，其所选关系都会参与发布。

同一开发批次开始新一轮后，按修订撤下该批旧发布并归档相应工作投影，核对公开目录、旧下载入口及活动投影。当前轮的中间结果用于内部接收、投影和预览，全部来源验收后才显式发布完整数据集，并从Plat数据集页头下载核对。发布样例验毕撤下，已替代的专项投影归档。发布历史及原值保留在数据库供溯源。

## 删除、保留与备份

资源归档/恢复/清除、提取移入已删除/恢复/彻底删除、投影归档及产品撤下是不同操作。通过所属模块接口执行：运行中任务不能清除；被发布快照引用的投影不能单独彻底删除；有已接收事实引用的PDF受来源保护。IR/OCR是否可清理由引用与可重建状态决定，不按目录名批量删除。

来源清理预留与接收在数据库协调，清除后迟到的交付应明确拒绝。备份需同时覆盖原PDF/登记、冻结输入与结果、数据库及必要控制记录；PGlite停写关闭后复制完整目录，外部PostgreSQL采用其一致性备份工具。本仓库没有统一自动备份/跨机恢复命令，属于[待办](10-quality-and-work.md)，不能把导出CSV当完整备份。
