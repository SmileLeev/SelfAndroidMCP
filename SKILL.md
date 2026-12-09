---
name: shopping-agent
description: 通过 ADB 操作 Android 电商 App，按结构化控件树检索商品、验证 SKU 与实际价格并完成跨平台比价。仅用于只读商品检索，不执行加购、下单、支付或账号操作。
---

# Shopping Agent

## 何时使用

用户要求在国内电商 App（淘宝/天猫、京东、拼多多、闲鱼、抖音商城、1688）中按自然语言条件检索商品、比较价格、验证规格时使用。

## 调用方式

1. 优先调用 `searchProducts` 一次性完成检索：传入平台、关键词、筛选条件与选项。
2. 需要分步控制时，按顺序调用设备级工具：`launchApp` → `getUiTree` → `click` → `input` → `scroll` → `getUiTree`。
3. 候选商品需要核价时调用 `getProductDetail`、`getProductSkus`、`verifyPrice`。
4. 多平台结果汇总使用 `compareProducts`。
5. 任务中断后使用 `resumeSearch(taskId)` 从上次页码继续采集。
6. 需要中断运行中的任务时调用 `pauseTask(taskId)` 或 `cancelTask(taskId)`，并用 `getTaskProgress(taskId)` 查询状态、页码与已采集数量；返回中的 `resumable` 表示能否续采，`hint` 给出下一步操作建议。暂停后可用 `resumeSearch` 续采，取消后不可续采。
7. 遇到验证码或安全验证时任务进入 `manual_required`，提示用户在设备上完成验证后调用 `resumeSearch(taskId)` 从当前页继续。需要观测输出 Token 时调用 `getTokenStats()`，返回按工具累计的估算值（非真实计费）。

## 输出约定

- 只返回结构化商品数据，不返回原始 XML 控件树和整屏截图。
- 价格必须区分展示价、SKU 价、券后价与到手价；无法确认的字段返回 `null` 并说明原因，不得推测。
- 操作节点使用控件树返回的短 ID，并在 `click` 时回传同一 `pageVersion`，防止使用过期节点。

## 安全约束

- 默认只读：允许启动 App、搜索、浏览、选规格、读取价格与分享链接。
- 禁止加入购物车、领取优惠券、下单、支付、修改账户信息、发送消息。
- 遇到验证码、安全验证或未知页面时暂停任务并转人工接管。
- 不访问白名单以外的 App，不上传无关截图，不记录账号与支付信息。
