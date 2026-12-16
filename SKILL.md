---
name: shopping-agent
description: 通过 ADB 操作 Android 电商 App，按结构化控件树检索商品、验证 SKU 与实际价格并完成跨平台比价。仅用于只读商品检索，不执行加购、下单、支付或账号操作。
---

# Shopping Agent

## 何时使用

用户要求在国内电商 App（淘宝/天猫、京东、拼多多、闲鱼、抖音商城、1688）中按自然语言条件检索商品、比较价格、验证规格时使用。

## 调用方式

1. 优先调用 `searchProducts`。用户要可购买推荐或核实到手价时，传入 `purchase`，使用明确提供的规格、数量、计量单位、总预算和收货地区。缺少影响核价的条件时向用户说明缺口，避免代填地区和优惠资格。
2. 需要分步控制时，按顺序调用设备级工具：`launchApp` → `getUiTree` → `click` → `input` → `scroll` → `getUiTree`。
3. 候选商品需要核价时调用 `getProductDetail`、`getProductSkus`、`verifyPrice`。
4. 普通检索可用 `compareProducts` 汇总。采购模式已按合格报价总价排序，按原顺序展示 `products` 和 `purchase.choices`。
5. 任务中断后使用 `resumeSearch(taskId)` 从上次页码继续采集。
6. 搜索响应返回前，可在同一会话用 `listTasks` 获取正在运行的任务 ID。需要中断任务时调用 `pauseTask(taskId)` 或 `cancelTask(taskId)`，并用 `getTaskProgress(taskId)` 查询状态、页码与已采集数量；返回中的 `resumable` 表示能否续采，`hint` 给出下一步操作建议。暂停后可用 `resumeSearch` 续采，取消后不可续采。
7. 遇到验证码或安全验证时任务进入 `manual_required`，提示用户在设备上完成验证后调用 `resumeSearch(taskId)` 从当前页继续。需要观测输出 Token 时调用 `getTokenStats()`，返回按工具累计的估算值（非真实计费）。

## 输出约定

- 只返回结构化商品数据，不返回原始 XML 控件树和整屏截图。
- 价格必须区分展示价、SKU 价、券后价与到手价；无法确认的字段返回 `null` 并说明原因，不得推测。
- 操作节点使用控件树返回的短 ID，并在 `click` 时回传同一 `pageVersion`，防止使用过期节点。

采购模式输出约定

- `products` 为已核实推荐。`purchase.next_action` 已把首条报价写成可直接照做的下单动作（平台与店铺、页面未写明时的新旧状态确认、所选规格文案、件数与折算数量、可购数量、总价与配送地区、单位价、已核实链接），可直接转述给用户，不必再自行拼装。`purchase.choices` 的 `rank` 对应商品顺序，第一项是扫描范围内最低已核实价。可展示备选的价格明细、所选规格与链接，并说明已确认的售后偏好；`title` 为 `null` 表示详情页只读到页签或平台名，不要据此编造商品名，可改用 `sku` 与链接说明；`packages`、`quantity` 与 `unit` 说明实际下单包数和折算数量，多包采购按包数展示并给出单位价；`applied_promotion` 与 `applied_discount` 说明总价用到的优惠和优惠金额，`base_total` 为优惠前金额，`conditional_totals` 给出需满足条件才可使用的更低总额及其条件说明，`condition` 为已核实的新旧状态，`confirmed_services` 为 `purchase.service_tags` 中详情页已确认支持的售后条件，`delivery_region` 为该运费对应的已核实配送地区。
- `purchase.pending` 为待确认项，根据 `checks` 指出要复核的内容，并按 `verification_stage` 与 `next_action` 说明阻塞原因和下一步操作。`checks.stock` 给出实际可购数量、差额或需确认的库存提示，不要自行假设库存充足；`checks.sku` 指出详情页标题不能用于核对时，应按规格面板确认所选规格；页面规格属性的键名与 `purchase.sku` 不同时，会直接列出页面实际键名，按该键名调整 `purchase.sku` 后重试；`checks.quantity` 说明是页面未标注单件容量、包装量读不出单件数量，还是与 `purchase.unit` 不能换算，按其中的建议改用页面单位、按件计数或省略 purchase.unit 按整份规格购买后重试。证据过期时阶段为 `evidence_stale`，应重新检索或用 `verifyPrice` 复核链接后再给建议。详情页打开或读取被平台验证打断时阶段为 `opening_detail` 或 `reading_detail`，应等设备验证完成后调用 `resumeSearch` 继续采集其余商品，该候选需重新检索或用 `verifyPrice` 复核；平台验证中断整轮核价时，尚未进入核价的其余候选阶段为 `manual_required`，同样先完成验证再续采，`purchase.next_action` 会带上该平台的人工验证原因；待确认项没有 `next_action` 时，按 `checks` 补齐证据后重新核价。展示价和 `conditional_totals` 应标明适用条件。待确认项不要混入已核实推荐或最低价排名。若某项 `checks` 指向 `verifyPrice` 且商品带有 `product_url`，用同一 `purchase` 调用 `verifyPrice` 复核该链接后再给出建议。
- 结果为空或只有待确认项时，说明当前缺少的证据，并可直接转述 `purchase.next_action` 给出的下一步（调整哪项采购条件、是否改用 `verifyPrice` 或重新检索）。通过 `purchase.coverage` 和 `stats` 交代已覆盖的平台、时间或扫描预算、平台失败及待续采状态；结果为空是因为平台未完成检索时，`next_action` 会直接说明是时间预算用完、暂停或取消、人工验证、平台失败还是未注册适配器，按该原因处理后重试或续采；`stop_reason` 为 `limit` 或 `max_pages` 表示检索已按 `purchase.scan_limit` 数量上限或页数上限收尾，扫描范围外可能还有更低报价，`next_action` 会指出要提高的字段；`verify_budget_exhausted` 为 `true` 时说明有候选因核价额度不足而未核价（`verification_stage` 为 `verify_page_budget` 表示用尽的是 `purchase.verify_per_page` 的每页额度，只提高 `verify_limit` 不会解锁这些候选）；`pending_omitted` 大于 0 时说明还有待确认项因 `limit` 未展示，`choices_omitted` 大于 0 时说明已核实报价被 `limit` 截断，应提高 `limit` 后再给建议。

## 安全约束

- 默认只读：允许启动 App、搜索、浏览、选规格、读取价格与分享链接。
- 禁止加入购物车、领取优惠券、下单、支付、修改账户信息、发送消息。
- 遇到验证码、安全验证或未知页面时暂停任务并转人工接管。
- 不访问白名单以外的 App，不上传无关截图，不记录账号与支付信息。
- 避免重复访问同一商品：同一会话不对同一商品重复回跳外部商品链接；详情已由标准商品链接直接打开时不再跳转，已核对过的链接在同一会话内直接复用。
- 配送摘要已覆盖目标收货地区时，不打开收货地址页；规格面板与地址弹层每次核价最多开合一次。
- 页面操作保持人工节奏：点击、返回与打开链接之间留随机间隔，不做固定频率的连续操作。
- 原生商品列表不使用二次开卡回验；OCR 列表最多回验一次身份，且不得扩大到其他平台。
