# **Android 电商 App 智能商品检索系统技术方案**

> 版本：V1.0\
> 目标环境：Android 13 真机、PC、ADB、Codex\
> 应用场景：国内电商平台智能商品检索、筛选、比价\
> 核心原则：结构化数据优先、低 Token 消耗、低侵入性、高可靠性、可扩展

## **1. 项目背景**

利用电脑端大模型应用（如 Codex），通过 ADB 连接 Android 手机，实现对国内电商 App 的自动化操作，根据用户自然语言描述检索符合要求的商品，并完成商品信息提取、规格验证、价格比较及推荐。

目标支持平台：

- 淘宝 / 天猫
- 京东
- 拼多多
- 闲鱼
- 抖音商城
- 1688

传统 Mobile Agent 主要采用截图、视觉模型识别、坐标点击的循环操作模式。这种模式存在推理耗时长、Token 消耗较高、操作准确率不稳定、重复识别以及批量检索效率低等问题。

本方案采用结构化界面数据优先的混合架构，尽可能由确定性程序完成操作和数据处理，仅在必要时调用大模型。

## **2. 建设目标**

| 目标         | 具体要求               |
| ---------- | ------------------ |
| 低 Token 消耗 | 避免频繁向大模型发送截图和完整控件树 |
| 高执行效率      | 支持批量操作、自动翻页、数据缓存   |
| 高可靠性       | 支持状态检测、超时处理、异常恢复   |
| 高兼容性       | 适配国内主流电商 App       |
| 低侵入性       | 无需 Root、无需修改目标 App |
| 可扩展性       | 支持新增电商平台及业务能力      |
| 数据准确性      | 验证商品规格、SKU、实际价格    |
| 安全性        | 禁止未经授权的交易及账号操作     |
| 低维护成本      | 优先使用成熟开源基础设施       |

## **3. 技术选型**

### **3.1 主流开源方案**

| 项目                      | 技术路线        | 成熟度   | Token经济性 | 推荐程度  |
| ----------------------- | ----------- | ----- | -------- | ----- |
| uiautomator2            | Android 控件树 | 高     | 高        | ★★★★★ |
| Mobile MCP              | 控件树＋视觉      | 较高    | 高        | ★★★★★ |
| Appium                  | 跨平台自动化      | 高     | 高        | ★★★★☆ |
| DroidRun / MobileRun    | 无障碍服务＋视觉    | 较高    | 高        | ★★★★☆ |
| Airtest                 | 图像匹配＋控件     | 高     | 较高       | ★★★☆☆ |
| Maestro                 | 声明式 UI 自动化  | 高     | 高        | ★★★☆☆ |
| Open-AutoGLM            | 视觉模型＋ADB    | 较高    | 较低       | ★★★☆☆ |
| 自研 AccessibilityService | 原生无障碍服务     | 取决于实现 | 高        | ★★★☆☆ |

以上评价针对本项目的需求，不代表经过实际测试的成功率排名。

### **3.2 开源项目地址**

| 项目                   | GitHub                                                                                           |
| -------------------- | ------------------------------------------------------------------------------------------------ |
| uiautomator2         | [openatx/uiautomator2](https://github.com/openatx/uiautomator2?utm_source=chatgpt.com)           |
| Mobile MCP           | [mobile-next/mobile-mcp](https://github.com/mobile-next/mobile-mcp?utm_source=chatgpt.com)       |
| DroidRun / MobileRun | [droidrun/mobilerun](https://github.com/droidrun/mobilerun?utm_source=chatgpt.com)               |
| MobileRun Portal     | [droidrun/mobilerun-portal](https://github.com/droidrun/mobilerun-portal?utm_source=chatgpt.com) |
| Open-AutoGLM         | [zai-org/Open-AutoGLM](https://github.com/zai-org/Open-AutoGLM?utm_source=chatgpt.com)           |
| Appium               | [appium/appium](https://github.com/appium/appium?utm_source=chatgpt.com)                         |
| Airtest              | [AirtestProject/Airtest](https://github.com/AirtestProject/Airtest?utm_source=chatgpt.com)       |
| Maestro              | [mobile-dev-inc/maestro](https://github.com/mobile-dev-inc/maestro?utm_source=chatgpt.com)       |
| PaddleOCR            | [PaddlePaddle/PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR?utm_source=chatgpt.com)       |

### **3.3 最终推荐技术栈**

| 模块            | 推荐技术           |
| ------------- | -------------- |
| 大模型 Agent     | Codex          |
| 通用手机操作        | Mobile MCP     |
| Android 自动化驱动 | uiautomator2   |
| 设备通信          | USB ADB        |
| 本地 OCR        | PaddleOCR      |
| 本地图像处理        | OpenCV         |
| 视觉识别兜底        | 多模态大模型         |
| 业务逻辑          | Python         |
| 工具协议          | MCP / CLI      |
| 任务规范          | Codex Skill    |
| 数据存储          | SQLite         |
| 数据校验          | Pydantic       |
| 日志记录          | Python Logging |
| Android 辅助服务  | 后续按需开发         |

## **4. 系统总体架构**

flowchart TD
    U[用户自然语言需求] --> A[Codex Agent]
    A --> S[Shopping Skill]
    S --> M[Shopping MCP Server]
    M --> P[任务调度与状态管理]
    P --> T[淘宝 Adapter]
    P --> J[京东 Adapter]
    P --> D[拼多多 Adapter]
    P --> X[闲鱼 Adapter]
    T --> E[统一设备操作层]
    J --> E
    D --> E
    X --> E
    E --> UI[uiautomator2]
    E --> OCR[PaddleOCR]
    E --> CV[OpenCV]
    E --> V[Vision LLM]
    UI --> ADB[ADB]
    OCR --> ADB
    CV --> ADB
    V --> ADB
    ADB --> PHONE[Android 13 真机]
    P --> DB[(SQLite)]
    DB --> R[商品筛选与比价]
    R --> A

### **4.1 架构分层**

| 层级      | 职责                 |
| ------- | ------------------ |
| Agent 层 | 理解用户需求、制定检索策略、最终评价 |
| Skill 层 | 定义业务流程、操作规范、筛选规则   |
| MCP 层   | 提供结构化工具调用接口        |
| 业务层     | 商品检索、SKU验证、价格计算、去重 |
| 平台适配层   | 处理各电商 App 的界面和业务差异 |
| 设备操作层   | 获取控件树、点击、滑动、输入     |
| 感知层     | 控件树、OCR、图像识别       |
| 通信层     | ADB 设备连接及数据传输      |
| 存储层     | 商品数据、任务状态、缓存、日志    |

## **5. 界面数据获取策略**

### **5.1 多级降级机制**

系统不应默认采用截图识别，而应按照数据获取成本和可用性进行逐级降级。

**L0**

**官方授权 API / 可访问的 DOM**

直接获取结构化业务数据

当前层无法满足需求时降级

**L1**

**UIAutomator / Accessibility**

默认获取界面文本、节点、层级及操作能力

当前层无法满足需求时降级

**L2**

**本地 OCR**

识别控件树未暴露的文字

当前层无法满足需求时降级

**L3**

**OpenCV 图像匹配**

识别固定图标、按钮和常见弹窗

当前层无法满足需求时降级

**L4**

**多模态大模型**

处理复杂图片和未知界面

当前层无法满足需求时降级

**L5**

**人工接管**

处理验证码、安全验证及异常情况

### **5.2 控件树数据获取**

优先读取 Android Accessibility Tree，提取以下属性：

| 属性                 | 用途           |
| ------------------ | ------------ |
| text               | 商品名称、价格、按钮文字 |
| contentDescription | 图标及控件语义描述    |
| resourceId         | 控件定位         |
| className          | 控件类型识别       |
| bounds             | 控件坐标         |
| clickable          | 点击能力         |
| scrollable         | 滚动能力         |
| enabled            | 可用状态         |
| selected           | 规格选中状态       |
| children           | 节点层级关系       |
| actions            | 支持的操作        |

原始数据示例：

```
<node
    text="A4打印纸 80g 2500张"
    class="android.widget.TextView"
    clickable="false"
    bounds="[220,350][900,410]"
/>
```

精简后的数据：

```
{
  "id": 12,
  "type": "product",
  "title": "A4打印纸 80g 2500张",
  "price": 79.9,
  "sales": "2000+",
  "clickable": true
}
```

大模型仅需要根据节点 ID 或商品引用执行操作，不需要自行计算坐标。

### **5.3 控件树优化**

原始 XML 控件树不应直接发送给大模型。

预处理规则：

- 删除无有效语义的布局节点。
- 合并重复文本和冗余属性。
- 保留商品卡片的层级关系。
- 保留有效交互节点。
- 对节点生成短 ID。
- 在本地保存坐标映射关系。
- 对控件树生成状态指纹。
- 仅返回新增或变化的数据。
- 节点引用与页面版本绑定，防止使用过期节点。

## **6. Token 消耗优化**

### **6.1 核心优化方向**

系统应同时降低单次调用的数据量和大模型调用次数。

| 优化方式   | 实现方法            |
| ------ | --------------- |
| 控件树裁剪  | 删除无关节点和属性       |
| 语义提取   | 将控件树转换为业务 JSON  |
| 增量同步   | 只返回发生变化的数据      |
| 批量操作   | 一次调用完成连续操作      |
| 本地筛选   | 使用代码处理价格、规格条件   |
| 本地缓存   | 避免重复读取商品        |
| 本地 OCR | 避免将文字图片发送给模型    |
| 局部截图   | 只截取必要的识别区域      |
| 延迟视觉识别 | 其他方案失败后才调用视觉模型  |
| 确定性流程  | 固定业务流程不交给模型逐步决策 |

实现上，MCP Server 对每次工具响应估算输出 Token（CJK 约 1 Token/字，其余约 4 字符/Token），写入 `result._meta.estimatedTokens` 并按工具累计到 `TokenStats`，用于本地观测与回归对比；该数值为启发式估算，不代表真实模型计费。

### **6.2 数据量示意**

原始 XML 控件树

**10,000**

完整截图视觉输入

**1,500**

精简语义控件树

**600**

结构化商品数据

**250**

增量变化数据

**80**

单位：Token。假设性示例，非实际测试结果。实际消耗取决于页面复杂度、模型及图像处理方式。

### **6.3 传统方案与优化方案对比**

传统方案：

flowchart TD
    A[获取截图] --> B[大模型识别]
    B --> C[大模型决策]
    C --> D[执行点击或滑动]
    D --> A

优化方案：

flowchart TD
    A[大模型生成检索策略] --> B[程序批量执行]
    B --> C[读取结构化控件树]
    C --> D[本地解析商品]
    D --> E[本地筛选与去重]
    E --> F{检索完成?}
    F -->|否| B
    F -->|是| G[返回结构化商品结果]
    G --> H[大模型综合评价]

对于重复性较高的商品检索任务，第二种方案更适合长期使用。

## **7. 国内电商平台适配**

### **7.1 平台差异**

| 平台      | 主要适配难点          | 重点提取数据       |
| ------- | --------------- | ------------ |
| 淘宝 / 天猫 | 动态渲染、优惠活动、多 SKU | 规格、券后价、销量    |
| 京东      | 地区库存、PLUS价格     | 自营标识、实际售价、配送 |
| 拼多多     | 拼单价、弹窗、多规格低价展示  | 拼单价、规格、优惠条件  |
| 闲鱼      | 非标准描述、图片文字      | 成色、型号、维修记录   |
| 抖音商城    | 图文视频混合、动态组件     | 商品规格、价格、店铺   |
| 1688    | 阶梯价格、起订量        | 批发价、数量、混批条件  |

### **7.2 平台适配器设计**

所有平台实现统一接口：

```
class BaseShoppingAdapter:    def launch(self):        pass    def search(self, keyword):        pass    def apply_filters(self, filters):        pass    def get_product_list(self):        pass    def open_product(self, product_ref):        pass    def get_product_detail(self):        pass    def get_skus(self):        pass    def get_actual_price(self, sku):        pass    def get_product_link(self):        pass    def scroll_next(self):        pass    def recover(self):        pass
```

具体实现：

```
class TaobaoAdapter(BaseShoppingAdapter):    passclass JDAdapter(BaseShoppingAdapter):    passclass PDDAdapter(BaseShoppingAdapter):    passclass XianyuAdapter(BaseShoppingAdapter):    pass
```

平台适配器负责解决页面差异，Codex 不需要了解每个平台具体的控件结构。

## **8. 商品数据模型**

### **8.1 商品基础数据**

```
{
  "platform": "taobao",
  "product_id": "123456",
  "title": "A4打印纸 80g",
  "brand": "示例品牌",
  "shop_name": "示例旗舰店",
  "display_price": 59.9,
  "actual_price": 79.9,
  "original_price": 99.9,
  "shipping": 0.0,
  "sales": 2000,
  "specifications": {
    "size": "A4",
    "weight": "80g",
    "quantity": 2500
  },
  "unit_price": 0.03196,
  "product_url": null,
  "price_verified": true,
  "data_source": "accessibility",
  "confidence": 0.98,
  "collected_at": "2026-12-07T18:00:00+08:00"
}
```

以上为模拟数据，仅用于定义数据结构。

### **8.2 SKU 数据模型**

```
{
  "sku_id": "sku_001",
  "attributes": {
    "克重": "80g",
    "规格": "A4",
    "数量": "5包"
  },
  "quantity": 2500,
  "price": 79.9,
  "available": true,
  "selected": true,
  "promotion": {
    "coupon": 10,
    "conditional_discount": null
  }
}
```

### **8.3 数据准确性要求**

搜索结果页价格不能直接作为最终比价依据。

必须区分搜索展示价格、指定 SKU 价格、优惠券后价格、条件优惠价格、会员价格、运费及实际可获得的到手价格。

无法确认的字段应返回 `null`，并记录原因，不允许大模型自行推测。

## **9. MCP 接口设计**

### **9.1 设备级接口**

```
interface DeviceTools {
  listDevices(): Device[];

  launchApp(packageName: string): Result;

  getUiTree(): UiTree;

  getUiDiff(): UiDiff;

  click(nodeId: string): Result;

  input(text: string): Result;

  scroll(direction: string): Result;

  back(): Result;

  waitFor(selector: Selector): Result;

  screenshot(region?: Region): Image;

  batchExecute(actions: Action[]): Result[];
}
```

### **9.2 业务级接口**

```
interface ShoppingTools {
  searchProducts(
    params: SearchParams
  ): Product[];

  collectProducts(
    params: CollectParams
  ): Product[];

  getProductDetail(
    productRef: string
  ): ProductDetail;

  getProductSkus(
    productRef: string
  ): SKU[];

  verifyPrice(
    params: { platform: string; productRef: string }
  ): PriceResult;

  verifyPrice(
    params: { platform: string; productUrl: string; purchase: PurchaseRequirements }
  ): { products: Product[]; purchase: PurchaseResult; excluded: ExcludedItem[] };

  compareProducts(
    params: CompareParams
  ): CompareResult;

  resumeSearch(
    taskId: string
  ): SearchResult;

  pauseTask(
    taskId: string
  ): TaskProgress;

  cancelTask(
    taskId: string
  ): TaskProgress;

  getTaskProgress(
    taskId: string
  ): TaskProgress;

  getTokenStats(
  ): TokenStatsSnapshot;
}
```

`TaskProgress` 包含 `status`、`page`、`collected`、`error`、`resumable` 与 `hint`；`getTokenStats` 返回本次会话按工具累计的输出 Token 估算，用于本地观测与对照实验。

### **9.3 推荐调用方式**

```
{
  "platforms": [
    "taobao",
    "jd",
    "pdd"
  ],
  "keyword": "A4打印纸",
  "filters": {
    "weight": "80g",
    "quantity_min": 2500,
    "price_max": 100
  },
  "options": {
    "limit": 50,
    "verify_sku": true,
    "deduplicate": true,
    "sort_by": "unit_price"
  }
}
```

`filters.price_min` / `filters.price_max` 在核价后按已核实的实际价判断，`verify_sku` 关闭时按展示价判断。`filters.weight` 与 `filters.quantity_min` 从规格和标题解析，无法解析时分别返回 `weight_unverified` / `quantity_unverified`，冲突返回 `weight_mismatch` / `quantity_below_min`。`filters.brand` 只接受商品字段或规格中的品牌证据，未知返回 `brand_unverified`，冲突返回 `brand_mismatch`。品牌与 `exclude_keywords` 匹配统一执行 NFKC、大小写折叠和去空白。`options.scan_limit` 单独限制每平台扫描候选数，默认等于 `limit`；采集后先筛选和排序，再按 `limit` 截断返回。

Codex 负责生成检索参数，MCP Server 负责执行完整的检索任务。

## **10. 任务执行流程**

flowchart TD
    A[接收用户需求] --> B[解析商品检索条件]
    B --> C[选择电商平台]
    C --> D[启动目标 App]
    D --> E[执行关键词搜索]
    E --> F[应用筛选条件]
    F --> G[批量读取商品列表]
    G --> H[本地初步筛选]
    H --> I[商品去重]
    I --> J[进入候选商品详情]
    J --> K[验证 SKU]
    K --> L[验证实际价格]
    L --> M{是否满足条件}
    M -->|是| N[保存商品数据]
    M -->|否| O[记录排除原因]
    N --> P{是否完成检索}
    O --> P
    P -->|否| G
    P -->|是| Q[跨平台比较]
    Q --> R[生成最终推荐结果]

## **11. 项目目录设计**

```
shopping-agent/
├── README.md
├── pyproject.toml
├── config.yaml
├── SKILL.md
│
├── mcp_server/
│   ├── server.py
│   ├── device_tools.py
│   └── shopping_tools.py
│
├── core/
│   ├── config.py
│   ├── device.py
│   ├── adb.py
│   ├── ui_tree.py
│   ├── ui_diff.py
│   ├── selector.py
│   ├── action.py
│   ├── state.py
│   ├── recovery.py
│   ├── safety.py
│   ├── image.py
│   └── token_stats.py
│
├── perception/
│   ├── accessibility.py
│   ├── ocr.py
│   ├── template_match.py
│   ├── pipeline.py
│   └── vision.py
│
├── adapters/
│   ├── base.py
│   ├── taobao.py
│   ├── jd.py
│   ├── pdd.py
│   ├── xianyu.py
│   ├── douyin.py
│   └── ali1688.py
│
├── services/
│   ├── search.py
│   ├── collector.py
│   ├── product_parser.py
│   ├── sku_parser.py
│   ├── price_calculator.py
│   ├── deduplicator.py
│   └── comparator.py
│
├── models/
│   ├── product.py
│   ├── sku.py
│   ├── task.py
│   └── result.py
│
├── storage/
│   ├── database.py
│   ├── cache.py
│   └── repository.py
│
├── tests/
│   ├── fixtures/
│   ├── test_device.py
│   ├── test_ui_tree.py
│   ├── test_product_parser.py
│   └── test_adapters.py
│
├── data/
│   └── shopping.db
│
├── logs/
└── output/
```

## **12. 环境部署**

### **12.1 基础环境**

| 软件      | 建议配置                    |
| ------- | ----------------------- |
| Android | Android 13              |
| PC 操作系统 | Windows / macOS / Linux |
| Python  | 3.11 或兼容版本              |
| Node.js | 22 LTS 或项目支持版本          |
| ADB     | 最新稳定版 Platform Tools    |
| Codex   | 支持本地任务及 MCP 的版本         |
| 手机连接    | USB 优先                  |
| Root    | 不需要                     |

### **12.2 Android 设备配置**

开启开发者选项和 USB 调试，连接电脑后验证：

```
adb devices
```

小米设备如果能通过 ADB 读取控件树，但点击报 `INJECT_EVENTS`，在开发者选项中开启「USB 调试（安全设置）」并重启手机。重连后，先确认 `adb devices` 显示 `device`，再验证一次点击。测试机（Android 13）已实测重启后恢复自动点击。[scrcpy 设备要求](https://github.com/Genymobile/scrcpy#prerequisites)

获取设备信息：

```
adb shell getprop ro.build.version.release

adb shell wm size

adb shell wm density
```

获取当前界面控件树：

```
adb shell uiautomator dump /sdcard/window.xml

adb pull /sdcard/window.xml .
```

ADB 官方下载地址：

[https://developer.android.com/tools/releases/platform-tools](https://developer.android.com/tools/releases/platform-tools?utm_source=chatgpt.com)

### **12.3 Mobile MCP 安装**

通过 Codex CLI 注册：

```
codex mcp add mobile-mcp -- npx -y @mobilenext/mobile-mcp@latest
```

检查 MCP 配置：

```
codex mcp list
```

配置文件示例：

```
[mcp_servers.mobile-mcp]
command = "npx"
args = ["-y", "@mobilenext/mobile-mcp@latest"]
```

正式部署时建议锁定经过验证的版本，而不是长期使用 `latest`。

### **12.4 uiautomator2 安装**

```
pip install -U uiautomator2
```

验证设备连接：

```python
import uiautomator2 as u2

d = u2.connect()
print(d.info)
```

获取控件树：

```python
xml = d.dump_hierarchy(compressed=True)
print(xml)
```

启动淘宝：

```
d.app_start("com.taobao.taobao")
```

点击控件：

```
d(description="搜索栏", clickable=True).click()
```

输入中文：

```
d.send_keys("A4打印纸 80g")
```

向上滑动：

```
d.swipe_ext("up", scale=0.8)
```

### **12.5 本地 OCR 安装**

```
pip install paddlepaddle
pip install paddleocr
pip install opencv-python
```

OCR 应优先处理局部区域，例如商品标题、价格、SKU 选择区域，而不是每次识别整个屏幕。

上述安装命令属于部署参考，具体依赖版本及接口需要根据项目当前版本和操作系统进行验证。

## **13. 异常处理与可靠性设计**

| 异常场景     | 处理策略            |
| -------- | --------------- |
| ADB 连接断开 | 检测连接状态并有限次数重连   |
| 手机锁屏     | 检测亮屏状态并暂停任务，解锁后用 `resumeSearch` 续跑 |
| 页面加载超时   | 等待并有限次数重试       |
| 控件不存在    | 重新获取控件树         |
| 控件引用失效   | 更新页面版本和节点映射     |
| 控件树信息缺失  | 降级到本地 OCR       |
| 固定图标无法识别 | 使用 OpenCV 模板匹配  |
| 未知页面     | 降级到视觉模型         |
| 广告及普通弹窗  | 根据明确的关闭控件处理     |
| 商品重复     | 根据商品 ID、链接及指纹去重 |
| 商品价格变化   | 重新验证指定 SKU      |
| App 意外退出 | 检测前台包名并重新启动 App，结合任务状态恢复 |
| 验证码、安全验证 | 进入 `manual_required`，人工处理后 `resumeSearch` 从当前页续采 |
| 多次执行失败   | 终止当前任务并记录日志     |

### **13.1 状态机设计**

\#chatgpt-mermaid-\_r_604\_{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;font-size:14px;fill:rgb(255, 255, 255);}@keyframes edge-animation-frame{from{stroke-dashoffset:0;}}@keyframes dash{to{stroke-dashoffset:0;}}#chatgpt-mermaid-\_r_604\_ .edge-animation-slow{stroke-dasharray:9,5!important;stroke-dashoffset:900;animation:dash 50s linear infinite;stroke-linecap:round;}#chatgpt-mermaid-\_r_604\_ .edge-animation-fast{stroke-dasharray:9,5!important;stroke-dashoffset:900;animation:dash 20s linear infinite;stroke-linecap:round;}#chatgpt-mermaid-\_r_604\_ .error-icon{fill:rgba(255, 255, 255, 0.03137254901960784);}#chatgpt-mermaid-\_r_604\_ .error-text{fill:rgb(255, 255, 255);stroke:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_604\_ .edge-thickness-normal{stroke-width:1px;}#chatgpt-mermaid-\_r_604\_ .edge-thickness-thick{stroke-width:3.5px;}#chatgpt-mermaid-\_r_604\_ .edge-pattern-solid{stroke-dasharray:0;}#chatgpt-mermaid-\_r_604\_ .edge-thickness-invisible{stroke-width:0;fill:none;}#chatgpt-mermaid-\_r_604\_ .edge-pattern-dashed{stroke-dasharray:3;}#chatgpt-mermaid-\_r_604\_ .edge-pattern-dotted{stroke-dasharray:2;}#chatgpt-mermaid-\_r_604\_ .marker{fill:rgba(255, 249, 251, 0.4980392156862745);stroke:rgba(255, 249, 251, 0.4980392156862745);}#chatgpt-mermaid-\_r_604\_ .marker.cross{stroke:rgba(255, 249, 251, 0.4980392156862745);}#chatgpt-mermaid-\_r_604\_ svg{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;font-size:14px;}#chatgpt-mermaid-\_r_604\_ p{margin:0;}#chatgpt-mermaid-\_r_604\_ defs [id$="-barbEnd"]{fill:rgba(255, 249, 251, 0.4980392156862745);stroke:rgba(255, 249, 251, 0.4980392156862745);}#chatgpt-mermaid-\_r_604\_ g.stateGroup text{fill:rgb(31, 78, 148);stroke:none;font-size:10px;}#chatgpt-mermaid-\_r_604\_ g.stateGroup text{fill:rgb(255, 255, 255);stroke:none;font-size:10px;}#chatgpt-mermaid-\_r_604\_ g.stateGroup .state-title{font-weight:bolder;fill:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_604\_ g.stateGroup rect{fill:rgb(29, 40, 61);stroke:rgb(31, 78, 148);}#chatgpt-mermaid-\_r_604\_ g.stateGroup line{stroke:rgba(255, 249, 251, 0.4980392156862745);stroke-width:1;}#chatgpt-mermaid-\_r_604\_ .transition{stroke:rgba(255, 249, 251, 0.4980392156862745);stroke-width:1;fill:none;}#chatgpt-mermaid-\_r_604\_ .stateGroup .composit{fill:transparent;border-bottom:1px;}#chatgpt-mermaid-\_r_604\_ .stateGroup .alt-composit{fill:#e0e0e0;border-bottom:1px;}#chatgpt-mermaid-\_r_604\_ .state-note{stroke:rgb(58, 132, 63);fill:rgba(255, 255, 255, 0.03137254901960784);}#chatgpt-mermaid-\_r_604\_ .state-note text{fill:rgb(255, 255, 255);stroke:none;font-size:10px;}#chatgpt-mermaid-\_r_604\_ .stateLabel .box{stroke:none;stroke-width:0;fill:rgb(29, 40, 61);opacity:0.5;}#chatgpt-mermaid-\_r_604\_ .edgeLabel .label rect{fill:rgb(29, 40, 61);opacity:0.5;}#chatgpt-mermaid-\_r_604\_ .edgeLabel{background-color:rgba(28, 23, 23, 1);text-align:center;}#chatgpt-mermaid-\_r_604\_ .edgeLabel p{background-color:rgba(28, 23, 23, 1);}#chatgpt-mermaid-\_r_604\_ .edgeLabel rect{opacity:0.5;background-color:rgba(28, 23, 23, 1);fill:rgba(28, 23, 23, 1);}#chatgpt-mermaid-\_r_604\_ .edgeLabel .label text{fill:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_604\_ .label div .edgeLabel{color:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_604\_ .stateLabel text{fill:rgb(255, 255, 255);font-size:10px;font-weight:bold;}#chatgpt-mermaid-\_r_604\_ .node circle.state-start{fill:rgba(255, 249, 251, 0.4980392156862745);stroke:rgba(255, 249, 251, 0.4980392156862745);}#chatgpt-mermaid-\_r_604\_ .node .fork-join{fill:rgba(255, 249, 251, 0.4980392156862745);stroke:rgba(255, 249, 251, 0.4980392156862745);}#chatgpt-mermaid-\_r_604\_ .node circle.state-end{fill:rgb(31, 78, 148);stroke:transparent;stroke-width:1.5;}#chatgpt-mermaid-\_r_604\_ .end-state-inner{fill:transparent;stroke-width:1.5;}#chatgpt-mermaid-\_r_604\_ .node rect{fill:rgb(29, 40, 61);stroke:rgb(31, 78, 148);stroke-width:1px;}#chatgpt-mermaid-\_r_604\_ .node polygon{fill:rgb(29, 40, 61);stroke:rgb(31, 78, 148);stroke-width:1px;}#chatgpt-mermaid-\_r_604\_ [id$="-barbEnd"]{fill:rgba(255, 249, 251, 0.4980392156862745);}#chatgpt-mermaid-\_r_604\_ .statediagram-cluster rect{fill:rgb(29, 40, 61);stroke:rgb(31, 78, 148);stroke-width:1px;}#chatgpt-mermaid-\_r_604\_ .cluster-label,#chatgpt-mermaid-\_r_604\_ .nodeLabel{color:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_604\_ .statediagram-cluster rect.outer{rx:5px;ry:5px;}#chatgpt-mermaid-\_r_604\_ .statediagram-state .divider{stroke:rgb(31, 78, 148);}#chatgpt-mermaid-\_r_604\_ .statediagram-state .title-state{rx:5px;ry:5px;}#chatgpt-mermaid-\_r_604\_ .statediagram-cluster.statediagram-cluster .inner{fill:transparent;}#chatgpt-mermaid-\_r_604\_ .statediagram-cluster.statediagram-cluster-alt .inner{fill:rgba(255, 255, 255, 0.03137254901960784);}#chatgpt-mermaid-\_r_604\_ .statediagram-cluster .inner{rx:0;ry:0;}#chatgpt-mermaid-\_r_604\_ .statediagram-state rect.basic{rx:5px;ry:5px;}#chatgpt-mermaid-\_r_604\_ .statediagram-state rect.divider{stroke-dasharray:10,10;fill:rgba(255, 255, 255, 0.03137254901960784);}#chatgpt-mermaid-\_r_604\_ .note-edge{stroke-dasharray:5;}#chatgpt-mermaid-\_r_604\_ .statediagram-note rect{fill:rgba(255, 255, 255, 0.03137254901960784);stroke:rgb(58, 132, 63);stroke-width:1px;rx:0;ry:0;}#chatgpt-mermaid-\_r_604\_ .statediagram-note rect{fill:rgba(255, 255, 255, 0.03137254901960784);stroke:rgb(58, 132, 63);stroke-width:1px;rx:0;ry:0;}#chatgpt-mermaid-\_r_604\_ .statediagram-note text{fill:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_604\_ .statediagram-note .nodeLabel{color:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_604\_ .statediagram .edgeLabel{color:red;}#chatgpt-mermaid-\_r_604\_ [id$="-dependencyStart"],#chatgpt-mermaid-\_r_604\_ [id$="-dependencyEnd"]{fill:rgba(255, 249, 251, 0.4980392156862745);stroke:rgba(255, 249, 251, 0.4980392156862745);stroke-width:1;}#chatgpt-mermaid-\_r_604\_ .statediagramTitleText{text-anchor:middle;font-size:18px;fill:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_604\_ [data-look="neo"].statediagram-cluster rect{fill:rgb(29, 40, 61);stroke:url(#chatgpt-mermaid-\_r_604\_-gradient);stroke-width:1;}#chatgpt-mermaid-\_r_604\_ [data-look="neo"].statediagram-cluster rect.outer{rx:5px;ry:5px;filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_604\_ .node .neo-node{stroke:rgb(31, 78, 148);}#chatgpt-mermaid-\_r_604\_ [data-look="neo"].node rect,#chatgpt-mermaid-\_r_604\_ [data-look="neo"].cluster rect,#chatgpt-mermaid-\_r_604\_ [data-look="neo"].node polygon{stroke:url(#chatgpt-mermaid-\_r_604\_-gradient);filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_604\_ [data-look="neo"].swimlane.cluster rect{filter:none;}#chatgpt-mermaid-\_r_604\_ [data-look="neo"].node path{stroke:url(#chatgpt-mermaid-\_r_604\_-gradient);stroke-width:1px;}#chatgpt-mermaid-\_r_604\_ [data-look="neo"].node .outer-path{filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_604\_ [data-look="neo"].node .neo-line path{stroke:rgb(31, 78, 148);filter:none;}#chatgpt-mermaid-\_r_604\_ [data-look="neo"].node circle{stroke:url(#chatgpt-mermaid-\_r_604\_-gradient);filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_604\_ [data-look="neo"].node circle .state-start{fill:#000000;}#chatgpt-mermaid-\_r_604\_ [data-look="neo"].icon-shape .icon{fill:url(#chatgpt-mermaid-\_r_604\_-gradient);filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_604\_ [data-look="neo"].icon-shape .icon-neo path{stroke:url(#chatgpt-mermaid-\_r_604\_-gradient);filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_604\_ :root{--mermaid-font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;}IdleLaunchingSearchingCollectingVerifyingCompletedRecoveringManualRequiredFailed

系统需要保存任务进度，避免发生异常后从头开始检索。

实现上由 `TaskRepository` 按页持久化页码与已采集商品，异常后可用 `SearchService.resume(task_id)` 从上次页码继续采集，已采集商品通过去重器跳过。`pauseTask` 在页边界与核价循环中暂停任务，之后用 `resumeSearch` 续跑；`cancelTask` 进入 `CANCELLED` 终态，不再允许续采。命中验证码或安全验证时任务进入 `MANUAL_REQUIRED`，错误信息与 `getTaskProgress` 的 `hint` 会提示人工处理；用户完成验证后调用 `resumeSearch`，状态机允许由 `MANUAL_REQUIRED` 重新进入 `LAUNCHING` 并从当前页继续。

## **14. 兼容性测试与验收标准**

目前缺少足够可靠的公开数据，证明某个自动化框架在国内全部电商 App 中的成功率最高。因此必须进行真机测试。

### **14.1 测试指标及权重**

| 测试指标         | 权重       |
| ------------ | -------- |
| 商品标题及价格读取准确率 | 25%      |
| SKU 信息读取准确率  | 20%      |
| 控件树有效信息覆盖率   | 15%      |
| 连续操作成功率      | 15%      |
| 单次界面读取耗时     | 10%      |
| 中文输入成功率      | 5%       |
| Token 消耗     | 5%       |
| 异常恢复能力       | 5%       |
| **合计**       | **100%** |

### **14.2 测试矩阵**

2026-12-08 在 Android 13 测试机（机型与系统构建号已脱敏）上完成第三轮实测。通过 macOS 的 USB ADB 36.0.0、uiautomator2 3.9.0、本机系统 Vision OCR 和本项目 Shopping MCP 执行，关键词为「A4 打印纸」。本轮开启 `perception.enabled`，淘宝上限 8 件 / 3 页，京东、拼多多、抖音、闲鱼各采集 1～3 页。

| 测试项目 | 淘宝 10.48.30 | 京东 15.3.20 | 拼多多 7.62.0 | 闲鱼 7.23.80 | 抖音 35.3.0 | 1688 |
| --- | --- | --- | --- | --- | --- | --- |
| App 启动 | 通过 | 通过 | 通过 | 通过 | 通过 | 未安装 |
| 中文搜索 | 通过（首页和结果页均自动输入） | 通过 | 通过 | 入口可定位，中文输入阻塞；人工搜索后 `resumeSearch` 放行 | 通过（商城 Tab → 搜索 → 商品标签页） | 待测 |
| 商品列表读取 | OCR 8 件 / 3 页 | 控件树 5 件 | OCR 8 件 / 2 页 | 人工进入结果页后 OCR 2 件 | 控件树 4 件/屏，3 页 10 件 | 待测 |
| 商品标题读取 | 8/8，续行短尾已拼接，促销前缀已清理 | 通过（标题、店铺、销量均可读） | 8/8，已去掉角标/物流/评价行 | 2/2（标题受卡片截断） | 4/4（去掉图标前缀与评价短句） | 待测 |
| 商品价格读取 | 8 条；7 条与屏幕一致，1 条控件树卡片与当前屏展示不符待复核 | 5 条 | 8 条，与屏幕一致（价格行裁剪放大复识别） | 2/2 | 4/4 | 待测 |
| 自动翻页 | 3 页，同价标题变体去重 2 条 | 待测 | 2 页，重复 2 条 | 待测 | 3 页，无重复 | 待测 |
| 商品详情读取 | 通过，标题完整、展示价 ¥10.9 | 待测 | 待测 | 待测 | 待测 | 待测 |
| SKU 选择 | OCR 解析 8 个颜色分类，默认选中「【随机经济】70克/单包（500张）」 | 待测 | 待测 | 按需 | 待测 | 待测 |
| 实际价格验证 | ¥10.9，`price_verified=true` | 待测 | 待测 | 待测 | 待测 | 待测 |
| 商品链接提取 | 通过，分享面板 → 复制链接 → 剪贴板短链 | 待测 | 待测 | 待测 | 待测 | 待测 |
| OCR 降级 | macOS 系统 Vision 已内置接入 | 待测 | 已用于列表 | 已用于列表 | 控件树优先，OCR 兜底 | 待测 |
| 异常恢复 | 锁屏拦截 2.0s；解锁续采 25.7s（页 2 / 6 件 → 共 8 件，重复 3）；`adb reconnect` 后 21.1s 续采（重复 2） | 待测 | 待测 | 待测 | 待测 | 待测 |

淘宝本轮 `searchProducts` 返回 8 件 OCR 商品，逐条核对标题与补贴后展示价（示例：晨光 A4 打印纸 ¥12.5、得力 A4 复印纸 ¥17.9）。`stats.pages=3`、`stats.duplicates=2`，说明滑动后第二、三屏商品可被采集；本轮把标题续行（如「印纸整箱」）纳入行拼接并过滤筛选按钮、店铺订阅等界面文案，促销前缀「双12/天猫」在清洗阶段去掉。

详情核价从 OCR 卡片的坐标引用打开正确详情：标题读取完整，打开「共 17 款」面板后 OCR 解析出 8 个颜色分类，默认选中的「【随机经济】70克/单包（500张）」价格 ¥10.9 与页面一致，`price_verified=true`；分享面板的「复制链接」写入剪贴板后解析出 `https://e.tb.cn/...` 短链。本轮再次核对详情页：控件树与 OCR 均无「包邮/运费」文本，规格入口点击会落入图片预览，领券购买按钮属只读拦截，因此运费与店铺字段继续留空。

其他平台：京东列表维持 5 件，标题、店铺、销量均可读。拼多多改为 `prefer_ocr`，价格行先裁剪放大再做二次 OCR（修复 ¥189 被合并、实际为 ¥18.9 的小数点问题），标题按行分组并清洗角标/物流行；两页 8 件的价格、销量与屏幕展示一致，跨列借用的销量已被拦截。抖音搜索后自动切到「商品」标签，价格与销量改读 `contentDescription`，三页 10 件标题、价格、销量、店铺全部正确。闲鱼搜索框为自绘控件，系统限制禁止安装 ADBKeyboard，中文关键词需人工输入；现在人工搜索后只要结果页关键词匹配，`resumeSearch` 即可放行并继续采集（实测 2 件）。1688 仍未安装。

恢复能力按 §14.1 采样：淘宝任务在第 2 页已保存 6 件时请求暂停，锁屏后 `resumeSearch` 在 2.0s 内以「设备锁屏」拒绝并将任务保持为 `paused`；解锁后同一任务从第 2 页续采，25.7s 完成，最终 8 件、重复 3 条、扫描 2 页。另一任务暂停后执行 `adb reconnect` 模拟 USB 断连，等待设备重新上线（本次约 6.9 分钟，含一次 `adb kill-server/start-server`），`resumeSearch` 仍在 21.1s 内完成，最终 8 件、重复 2 条。两轮均未调用视觉模型，Token 消耗为 0；采集前后对比截图可复核标题与展示价。

### **14.3 建议验收目标**

| 指标              | 初期目标 | 成熟阶段目标 |
| --------------- | ---- | ------ |
| 基础操作成功率         | ≥95% | ≥99%   |
| 商品标题读取准确率       | ≥90% | ≥98%   |
| 商品价格读取准确率       | ≥90% | ≥98%   |
| SKU 读取准确率       | ≥85% | ≥95%   |
| 完整检索任务成功率       | ≥80% | ≥95%   |
| 商品去重准确率         | ≥95% | ≥99%   |
| 视觉模型调用占比        | ≤20% | ≤5%    |
| 相对视觉方案 Token 降幅 | ≥50% | ≥80%   |

以上为建议工程目标，不是已有项目的实测表现。不同平台可能需要设置不同的验收阈值。

### **14.4 真机验收步骤**

1. 记录设备型号、Android 与 App 版本、连接方式、驱动版本及测试关键词。通过 `adb devices -l`、MCP `listDevices` 和 `launchApp` 验证连通性与前台包名。
2. 为每个平台分别记录从首页和已有结果页发起搜索的结果。用结果页上显示的关键词确认输入与提交。保存每次的状态、失败原因和耗时，即使 `searchProducts` 返回 `completed`，也要核对实际采集条数。
3. 对照屏幕逐条核验商品标题与展示价。分别记录控件树和项目内置 OCR 的命中数、样本数及取样范围。进入下一屏后确认新商品能被采集和去重，仅滑动成功记为设备操作通过。
4. 从已识别的卡片打开详情，核对标题、可选 SKU、运费、优惠适用条件、页面可确认的价格和分享链接。价格与交易条件无法确认时记录缺失字段，停在只读界面。
5. 分别验证切到桌面后恢复前台、断开 USB 后重连、锁屏暂停后解锁并调用 `resumeSearch`、过期节点拦截和安全验证转人工。记录恢复后的页码、商品数和重复条数。
6. 按 §14.1 记录测试样本数、成功次数、读取耗时，以及同一任务下 MCP 的 `_meta.estimatedTokens`。跨平台覆盖和整体达标情况按 §14.3 的目标单独评估。

## **15. 安全与合规**

系统默认采用只读商品检索模式，限制操作范围。

| 操作       | 默认权限 |
| -------- | ---- |
| 启动电商 App | 允许   |
| 搜索商品     | 允许   |
| 浏览商品详情   | 允许   |
| 选择商品规格   | 允许   |
| 获取商品价格   | 允许   |
| 获取商品分享链接 | 允许   |
| 加入购物车    | 禁止   |
| 自动领取优惠券  | 禁止   |
| 自动下单     | 禁止   |
| 自动付款     | 禁止   |
| 修改账户信息   | 禁止   |
| 发送聊天消息   | 禁止   |
| 处理安全验证码  | 人工接管 |

其他安全要求包括限制访问的 App 白名单、限制操作频率、敏感信息脱敏、禁止上传无关截图、审查第三方 MCP 源码，以及避免绕过平台访问控制和安全机制。

## **16. 分阶段实施计划**

01

**第一阶段：可行性验证**

预计 1～2 天

安装 ADB、Mobile MCP、uiautomator2，验证手机连接、中文输入、控件树覆盖率及基本操作。

02

**第二阶段：基础自动化**

预计 3～5 天

实现统一设备操作接口、控件树裁剪、节点映射、页面状态识别及本地 OCR。

03

**第三阶段：电商平台适配**

预计 1～3 周

实现商品搜索、列表采集、详情解析、SKU验证、实际价格计算及商品去重。

04

**第四阶段：Agent 集成**

预计 3～5 天

实现 Shopping MCP Server、Codex Skill、结构化任务输入和商品推荐输出。

05

**第五阶段：性能与稳定性优化**

持续迭代

增量同步、批量操作、数据缓存、异常恢复、Token统计及自动化回归测试。

实施周期为初步估算，实际取决于 App 控件树覆盖率、平台适配难度及开发投入。

### **16.1 当前开发进度**

> 更新时间：2026-12-14

| 阶段 | 交付内容 | 状态 | 说明 |
| --- | --- | --- | --- |
| 第一阶段：可行性验证 | ADB / Mobile MCP / uiautomator2 真机验证 | 已完成首轮设备验证 | USB ADB 已连接 Android 13 真机。测试机重启后通过 uiautomator2 完成自动点击、中文输入和搜索提交。第三方 Mobile MCP 独立链路待测 |
| 第二阶段：基础自动化 | 统一设备操作层、控件树裁剪、增量 Diff、状态机、异常恢复、OCR | 部分通过真机 | 双驱动已实测读取控件树。uiautomator2 的列表滑动、前台恢复和旧节点拦截均已验证。macOS 端已接入系统 Vision OCR 并用于淘宝、拼多多、闲鱼列表与淘宝详情；锁屏拦截、解锁续采和 `adb reconnect` 后恢复已按 §14.1 记录样本与耗时。验证码转人工闭环已实现：任务进入 `manual_required` 后可由 `resumeSearch` 续采，并有单测覆盖，真机验收待补 |
| 第三阶段：电商平台适配 | 淘宝、京东、拼多多、闲鱼、抖音商城、1688 | 淘宝链路已打通 | 淘宝搜索、OCR 列表采集、详情、SKU 核价和分享链接已实测通过；京东搜索与列表（标题、店铺、销量）已校准；拼多多 OCR 配对与抖音商品列表本轮修复；闲鱼支持人工搜索后 `resumeSearch` 续采；1688 需已安装 App 的测试环境 |
| 第四阶段：Agent 集成 | Shopping MCP Server、设备/业务工具、Codex Skill | 淘宝任务控制已实测 | stdio MCP 握手、设备启动和淘宝搜索已实测。23 个工具（11 设备 + 11 业务 + 1 `getTokenStats`）已注册。RTX 3060 12GB 真机已验证运行中任务发现、暂停、进度、续采、取消、部分结果及淘宝链接回验；严格采购推荐仍缺目标 SKU、库存及地区运费证据。详见[真机验收记录](docs/recommendation-quality-plan.md#rtx-3060-12gb-真机验收) |
| 第五阶段：性能与稳定性优化 | 增量同步、批量执行、缓存、Token 统计、回归测试 | 已有单机样本 | 控件树读取耗时见 §14.2。已具备增量 Diff、SQLite 缓存、批量执行、本地 Token 估算与 `getTokenStats` 会话统计，检索结果按 `stats[].perception` 汇总各级感知命中数；连续操作成功率、批量性能及 Token 对照实验待采样 |

当前自动化测试与静态检查：

```
python3 -m pytest      # 1645 passed（含 OpenCV 模板测试）
python3 -m ruff check .  # All checks passed
```

已实现的安全约束：App 白名单校验（MCP `launchApp` 与业务检索）、设备操作最小间隔（`safety.min_action_interval`）、只读点击拦截（加入购物车/领券/下单/支付等关键词，`safety.read_only`）、只读检索与验证码转人工。

感知降级说明：`PerceptionPipeline.collect_products()` 依次尝试 L1 控件树、L2 本地 OCR、L3 模板匹配、L4 视觉模型（默认未注入则跳过），全部失败才返回 L5 人工接管；每级结果携带 `level`、`data_source`、`confidence` 与降级原因，且不推测缺失字段。L0 官方 API/DOM 需平台授权，当前未接入。在 `config.yaml` 或 `config.local.yaml` 中设置 `perception.enabled: true` 可由 MCP Server 自动装配该管线；`perception.ocr_engine` 支持 `auto`（macOS 用系统 Vision，其他平台用 PaddleOCR）、`macos_vision` 和 `paddle`，默认关闭以保持原有行为；`collect_products(ocr_region=...)` 可仅对指定区域执行 OCR，降低识别成本。

### **16.2 下一轮真机验收**

| 待完成任务 | 验收依据 |
| --- | --- |
| 1688 平台适配 | 需先安装 App 并完成搜索框与列表控件校准，再按 §14.2 补测 |
| 跨平台详情与 SKU | 京东、拼多多、抖音、闲鱼的详情标题、SKU 选项、实际价格与分享链接尚未逐项实测 |
| 淘宝列表价格复核 | 有 1 条控件树卡片价格（13.41）与当前屏幕展示不一致，需复核卡片归属后再更新准确率 |
| 采购任务多页续采 | RTX 3060 12GB 已验证第 1 页暂停、重启 App 后续采以及取消后不可续采，后续在第 2 页及之后暂停并检查累计核价预算、报价归属和去重 |
| 验证码转人工真机验收 | 在淘宝或京东触发验证码，确认任务进入 `manual_required`、进度提示可操作，人工完成验证后 `resumeSearch` 从当前页续采且不重复商品 |
| 视觉模型对照实验 | 当前全部走控件树/本地 OCR，Token 为 0；需在注入 L4 视觉模型后按 §14.1 统计调用占比与降幅，并对比 `stats[].perception` 各级命中数与 `getTokenStats` 估算值 |

### **16.3 商品推荐质量与开发优先级**

目标是在给定采集和核价预算内，提高前 3 项结果中至少有一件符合需求、可购买、可复核且价格有竞争力的概率。首轮以淘宝已验证的链路建立基线，再用相同标准扩展至京东、拼多多等平台。下表为待开发事项。

本轮已完成以下离线可靠性修复：本地筛选实现 `filters.weight`、`filters.quantity_min` 与品牌证据校验，价格上下限在核价后按实际价判断；采购模式同样把价格与品牌条件留到核价之后，按实际总价和已核实 SKU 品牌判断，证据已过期时保留为待确认而不是按旧价排除；非采购路径新增 `scan_limit`，过滤后继续补采候选并在排序后按 `limit` 截断；比较器对价格类排序优先已核实价格，并以平台、商品标识和归一化标题作为稳定排序键；`purchase.choices` 补充平台、商品链接与最早核验时间，过期证据在 `checks` 中提示重新核验。采购核价无法读取列表或详情商品编号时，身份证据标记为未知并说明可用 `verifyPrice` 复核；售后条件被详情页明确拒绝、以及新旧状态不符时，排除原因直接给出页面观察值。`verifyPrice` 直链核价时，输入链接编号与详情页不同会给出两个编号并说明无法确认同一商品；已选规格覆盖标题必要条件时不再因详情标题省略而排除，详情页未读到标题时则区分「未读到标题」与「标题不含条件」；续采已保存的报价同样按已核实规格放过标题初筛，避免详情标题省略型号时丢掉已核实推荐；直链未读到详情编号时提示换用可显示编号的链接，页面已选规格冲突时提示改选规格，且只有支持定向选择的平台才建议用 `purchase.sku_option_prefix` 重试；`purchase.choices` 的 `applied_promotion`、`applied_discount` 与 `conditional_totals` 直接说明总价用到的优惠、优惠金额和需满足条件才可使用的更低总额，`condition` 给出已核实的新旧状态，`delivery_region` 给出该运费对应的已核实配送地区；核价中途暂停时，未完成核价的候选阶段记为 `interrupted`，说明 `resumeSearch` 只继续采集其余商品、不会重新打开该卡片，需重新检索或用 `verifyPrice` 复核，而不是建议提高核价预算；续采时已保存但缺少证据的候选阶段记为 `resume_pending`，说明续采不会重新打开旧卡片，可用 `verifyPrice` 复核或重新检索；直链核价未读到商品名时，待确认项的 `title` 留空，不把页签文案当作商品名；`purchase.quantity` 与 `purchase.unit` 支持「500张×3包」「2×500g」「500张×20包/箱」这类组合包装，按一份规格包含的总量或外层包装个数与整箱数计算包数与总价，每件容量与整箱件数分段写的「500ml/瓶×12瓶/箱」「500张/包 20包/箱」「500张 20包/箱」以及抽纸规格「100抽×3包×24提」同样按每箱件数换算，括号内是同一计量另一种写法的「2.5kg/袋(5斤)」「5斤装（2.5kg）」按外侧标注读取，「500ml×12瓶（整箱）」「12瓶(整箱装)」按整箱读取，末尾「共2袋」与已标件数一致时按标注读取、对不上时保持待确认，同一字段用分号或逗号写两段标注（如「500ml；12瓶/箱」「500g×2袋，共1kg」）时按两侧标注合并，同一字段里用空格分隔两个字段名（如「净含量：500ml 规格：1×12瓶」「净含量500ml 规格1×12瓶」）时同样按两段标注合并、总量对不上时保持待确认，两个字段重复写同一包装件数（如「包装量：500g×2袋」「包装：2袋」）时按已标注读取、件数不同时保持待确认，括号里写整箱数的「500ml×12瓶（2箱）」按两箱换算，规格面板把容量与包装件数拆成两个字段（如「数量：500张」「包装：3包」，或「数量：1件」「净含量：500g」）时同样按容量乘件数换算，拆成三个字段（如「数量：500张」「包装：3包」「装箱：20箱」，或「净含量：500ml」「包装：12瓶」「装箱：2箱」）时按容量乘内层件数再乘整箱数换算，中层为盒时（如「净含量：500g」「包装：2袋/盒」「装箱：12盒/箱」）按盒、箱逐层记录，可按盒或按箱采购，两个件数字段都写整箱时保持待确认；「包」「袋」按同一层包装换算（如「规格：500g/袋」与「包装：3包」按 3 袋共 1500g 换算，可按克、袋或包核对），盒、箱等其他量词不并入；标题未读到时不再按条件不符排除，而是留给详情核价确认；未读到目标规格库存状态时，复核项直接提示在规格面板确认有货，页面给出「最后 N 件」「剩余 N 件」「仅剩最后 N 件」「最后1件左右」「剩2件」（件、个、套、袋等单位均可）或「即将售罄」「库存不足」「仅剩几件」「数量有限」这类库存紧张提示时，引用原提示再要求核对一次购买所需数量，提示里的数量先按页面量词换算成一次购买所需再判断，提示按箱内小包装计数时（如一份规格为 20 包/箱、页面提示「仅剩5包」）不会按数量充足放行，量词读不出与一份规格的换算关系时也只引用原提示要求核对；`purchase.next_action` 汇总本次应做的下一步，只缺配送、规格、库存、链接、商品身份或新旧状态时逐项给出对应动作（补 `purchase.region`、改 `purchase.sku`、确认有货、用 `verifyPrice` 复核等），待确认时说明是否同一阻塞并提示因 `limit` 未展示的待确认项数量（`limit=0` 时说明候选存在但未展示），无可下单候选时按主要排除原因给出可调整的采购条件；若候选为空是因为平台未完成检索，则按 `purchase.coverage` 的停止原因说明真实阻塞（时间预算用完、暂停或取消、人工验证、平台失败、未注册适配器），不会误报为「未扫描到匹配商品」；同时存在采购排除原因时，两者会一并给出。列表与详情的金额解析兼容千位分隔符：`¥2,699.00` 按 2699 读取，不会截断为 2；京东带分隔符的运费也不会被逗号拆成两段。多层包装标注同样按层换算：已标整箱后再用括号写箱数的「500ml×12瓶/箱（2箱）」按两箱读取，末尾补整箱数的「2.5kg/袋*4袋*5箱」、包与袋相邻两层的「10片×3包×20袋/箱」、逐层写明的「500g/袋，2袋/盒，12盒/箱」「100抽/包×6包/提×4提/箱」、先写箱内件数与整箱再补单件容量的「12瓶/箱 500ml」、物理量写在中间的「2袋×500g×3箱」以及括号外总量与括号内组成一致的「共2kg（500g×2袋×2盒）」均按各层件数连乘、整箱收尾换算；抽纸的层数（如「3层×100抽×6包」）只是纸张说明，不参与件数；四层「×」连乘与空格分段的「500g×2袋×6提×4箱」「100片/包 3包/盒 6盒/箱」按层换算，已标箱内件数后再写箱数的「12瓶/箱 6箱」按一份规格含该箱数换算，方头括号「【500g×2袋】」与末尾包装说明「500g×2袋 真空装」去掉后照常换算。装箱字段只写箱内件数时（如「装箱：12盒」「装箱：12瓶」）按每箱该件数读取，不会把一整箱当成一件；另一个字段只写「整箱」「整箱装」「箱装」时，含多件内层包装的一份规格按一整箱读取；规格前缀或后缀写容器的「盒装500ml×12瓶」「箱装500ml×12瓶」「500ml×12瓶 箱装」「24瓶整箱装550ml」「每箱24瓶」按盒内或箱内件数换算，可按盒、瓶或箱采购；抽纸层数写在抽数前的「3层100抽×24包」「3层100抽」按抽数乘包数换算；按片计量的「1.2g×100片」按每片重量乘片数换算；标注公差的「500g±5g」「500g（±5g）」按标称量换算；字段名写整箱并给出箱内件数的「整箱数量：24瓶」「装箱数：24瓶」「每箱：24瓶」按一整箱换算，可按瓶或箱采购，「装箱：2箱」仍按购买箱数读取；已标中层的「500g×2袋×6盒 整箱」在盒外再套一整箱，只写件数的「24×500ml 整箱」「箱装24×500ml」按箱内件数换算、不把件数读成箱数。括号里写单件容量的「24瓶装(500ml)」「12瓶(500g)」按件数乘容量换算，「1×24瓶 500ml」的「1×」只声明一件，括号里写整箱与箱内件数的「500ml×24瓶（整箱装2箱）」「500ml/瓶（整箱24瓶）」按整箱数乘箱内件数换算、箱内件数对不上时保持待确认，「净重5kg±0.1kg」按标称量读取，「10斤/箱（约5-6个）」的约数个数只是说明；只有件数没有容器量词时保持待确认。药品把每片/每粒剂量写在包装层前的「0.25g×24粒/盒」「500mg×24粒/盒」按每粒剂量乘盒内件数换算，「0.25g×24粒×10盒/箱」再按整箱盒数逐层连乘，「1.2g×100片/盒」与「装箱：10盒」按片、盒、箱逐层核对；卷、提、箱拆成三个字段的「100只/卷」「10卷/提」「装箱：6提」按最内层卷衔接逐层换算。页面写了包装件数却读不出上下层时（如「每箱24瓶」以外的残缺写法）保持待确认，不按一份一件猜测。按面积计量的「2.5㎡/卷 3卷」「4片 1.44㎡/箱」「4片/箱 1.44㎡」以及拆成「规格：4片」「包装：1.44㎡/箱」两个字段、再拆出「装箱：2箱」「数量：2箱」第三个字段的瓷砖按每卷、每箱面积与片数再乘箱数换算；「100g×10袋 1礼盒」把礼盒按外层包装读取；「20小包 共500g」「共500g 20小包」「10小袋」按小包装件数与总量换算；「12片装×4盒」「10双装×3包」里紧跟乘号的「装」按包装说明读取，「50只装 3包」「12支装 2盒」按每包件数乘包数换算，「每箱6瓶 2箱」「每片1.2g 100片」按每层件数换算，附加配件「+开瓶器」不影响已标件数。真机验收项仍按 §16.2 执行。

| 优先级 | 任务 | 验收条件 |
| --- | --- | --- |
| P0 | **明确采购条件和推荐资格。** 支持必选规格、包装量、预算、收货地区、新旧状态和用户明确要求的售后条件。商品身份、规格、库存、配送和链接分别记录证据与核验时间。按已核实、待确认、已排除输出候选及原因。 | 错款、错规格、缺货、不可配送和明确超预算的商品不会进入推荐。库存、运费或链接等关键证据缺失时，返回待确认原因和可执行的复核步骤；推荐为空时也能说明缺口。 |
| P0 | **核对同规格、同条件的真实成本。** 先确认目标 SKU 和购买数量，再用商品价、运费及用户确认可用的优惠计算总成本。区分基础价、条件价和已核实到手价；仅在单位可换算且满足采购数量时比较单位价。 | 同一批回归覆盖低价引流 SKU、错包装量、运费未知、会员专享、满额优惠和优惠不可叠加；只有价格构成可核实且条件适用时才公布已核实到手价。保留现有价格字段兼容性，并提供明确的核验范围。 |
| P1 | **扩大有效候选池并按价值分配核价预算。** 区分扫描上限、核价次数和返回条数。过滤后候选不足时，在总耗时和页数预算内继续翻页，按需使用规格别名和跨平台检索。优先核验符合规格且可能有价格优势的商品，同一型号的不同卖家报价保留为独立候选。 | 回归覆盖首页大多不合格、低价合格商品在后页、同款多卖家和单平台超时。已保存的有效候选可以继续比较，结果列出覆盖的平台、页数、停止原因及未完成平台。 |
| P1 | **先确认可买，再比较优惠。** 在符合需求且证据完整的候选中，按同条件总成本排序，并列时按用户偏好的售后、交付或卖家证据比较。分别给出最低已核实价和可靠备选，附规格、价格明细、链接与核验时间。 | 同一候选集的结果可复现，识别置信度、销量和评价不会单独决定卖家可靠性。价格过期或链接失效时提示复核，平台异常只影响其自身覆盖范围。 |
| P2 | **按质量数据决定扩平台和视觉投入。** 淘宝先完成价格与任务控制验收，再逐个平台补详情、SKU 与配送证据。仅在已定位有价值候选因识别失败漏采时做视觉模型对照。 | 对照实验记录新增有效候选、误识别、核价成本和耗时。视觉模型推断仍按待确认处理。 |

**回归与上线依据**

- 建立固定的人工标注样本，覆盖单件和多件包装、条件优惠、缺货、地区运费、链接失效、OCR 串价和后页低价。记录同一时间窗口内人工核验的可买报价、规格及价格构成，保存脱敏夹具。
- 用相同的平台、扫描页数、核价次数和时间预算比较现有流程与改进流程。报告前 3 项至少一件有效的任务比例、推荐误入率、已核实价格准确率、最低已知可买价命中率、空结果率及 P95 耗时，同时记录平台失败数和每项指标的样本分母。最低价以人工复核样本及实际扫描范围为准。
- 先记录基线，再根据样本规模确定量化目标。首轮合入条件为关键反例无误推荐，前 3 项有效命中率和最低已知可买价命中率至少有一项改善且另一项不下降，并保留暂停、续采、取消和部分结果回归。用固定夹具验证规则，用已授权真机验证库存、运费、优惠和链接时效。

可选采购模式通过 `searchProducts.purchase` 启用。例如 `{"sku":{"规格":"A4"},"region":"测试地区","max_total":80}`。模式启用后，`products` 只列证据齐全的候选，`purchase.pending` 列出需复核的商品和缺失字段。当前平台适配器尚未普遍提供配送及链接有效性证据，实际搜索可能只有待确认项。省略 `purchase` 继续使用原检索行为。

采购模式下，`purchase.scan_limit` 限制每个平台去重后读取的候选数，`purchase.max_pages` 限制每个平台的扫描页数，`verify_limit` 限制每个平台的核价尝试次数，`limit` 限制合计返回的推荐和待确认条数；因 `limit` 未展示的待确认项数量见 `purchase.pending_omitted`，已核实但未展示的可下单报价数量见 `purchase.choices_omitted`；两者都会在 `purchase.next_action` 中给出提高 `limit` 的下一步，同时存在时一并说明。可用 `purchase.timeout_seconds` 设置本次搜索的时间预算，在设备调用边界检查，到期保留已采集的候选。已发起的设备调用仍遵循各自的超时。各平台的停止原因和计数见 `purchase.coverage`；`verify_budget_exhausted` 为 `true` 表示有候选因核价次数或逐页额度不足而未核价，这些候选仍会出现在待确认项中并附下一步动作。续采沿用该平台任务已用的核价次数，时间预算对每次调用单独计算。可设置 `purchase.verify_per_page` 为后续页面预留核价额度。列表规格和标题只用于安排核价顺序，合格资格仍以详情证据为准。

采购模式的证据默认有效 900 秒，可通过 `purchase.evidence_max_age_seconds` 调整。缺少核验时间的证据需要复核，过期字段见 `purchase.pending[].stale`。

报价的 `purchase_price` 记录基础总价、运费、购买数量和实际采用的优惠。资格未确认或证据过期的更低价格列在 `conditional_totals`，需要核实适用条件后再用于推荐。因预算被排除的报价在 `excluded[].evidence_reasons.budget` 中给出已核实总价与预算；若存在预算内的条件价，待确认项会指出需确认的优惠名称和金额。其他采购排除项的 `evidence_reasons` 会说明具体原因，例如编号不一致、目标规格无货或目标地区不配送；能定位到列表卡片时同时带上 `product_ref`。

京东详情中观察到的会员价、新人价、参考价和换新估价保留在 `specifications.observed_sku_prices`。核实普通商品价格后，工具会采用目标地区配送行明确显示的无条件免邮或运费金额计算总价。配送状态已确认但运费缺失时，待核验项会指出仍需查看运费。

在 `purchase.choices` 中可查看最低已核实价和备选，`rank` 对应 `products` 的顺序。每项会带上 `title`、`shop_name`、`condition`（已核实新旧状态）、`delivery_region`（已核实配送地区）、`sku`（已核实规格）、`packages`、`quantity`、`unit`、`unit_price`、`shipping`、`base_total`、`applied_promotion`、`applied_discount` 与 `conditional_totals`，配合 `product_url` 可直接下单；总价用到优惠时可直接说明优惠名称与金额，资格未确认的更低总额列在 `conditional_totals` 并要求先确认条件。商品身份已核实时，`title` 与 `shop_name` 采用详情页读到的值，避免列表卡片的截断标题进入下单建议；详情标题只是页签、按钮或平台名时 `title` 为 `null`，不把页面文案当作商品名；此时只要链接、已选规格、库存、配送与总价都已核实，仍按 `sku` 与链接给出可下单建议。列表卡片未带商品编号但链接已核实时，`product_id` 会从已核实链接解析填充；短链无法解析时使用身份证据中记录的详情商品编号。总价相同的报价可用 `purchase.preferred_service_tags` 指定售后偏好。只有有时效内证据的偏好参与排序。待确认商品的复核动作见 `purchase.pending[].checks`；未完成核价时，`verification_stage` 与 `next_action` 会说明是核价次数耗尽、时间预算耗尽、未启用核价、卡片无法定位还是读取失败，以及下一步怎么做；核价次数或时间预算耗尽时，同时给出提高对应预算或对带商品链接的候选调用 `verifyPrice` 的路径。详情已打开但证据不全时同样返回 `evidence_collected` 阶段和下一步动作；详情页打开或读取被平台验证打断时记为 `opening_detail` 或 `reading_detail`，`next_action` 提示完成设备上的验证后可调用 `resumeSearch` 继续采集其余商品，该候选需重新检索或用 `verifyPrice` 复核；平台验证中断整轮核价时，尚未进入核价的其余候选阶段记为 `manual_required`，说明完成验证后 `resumeSearch` 续采、该候选需重新检索或用 `verifyPrice` 复核，汇总的 `purchase.next_action` 也会带上该平台的人工验证阻塞；若待确认项都没有 `next_action`，汇总不再指向该字段，改为提示按 `checks` 补齐证据后重新核价。全部必需证据都已过期时，阶段记为 `evidence_stale`，`next_action` 提示重新检索或用商品链接调用 `verifyPrice`；规格或配送证据过期导致总价失效时，`checks.total` 直接说明依赖字段已过期、原总价需重新核定。未提供 `purchase.region` 时，配送项会直接提示补充地区；详情页读到的配送地区与请求不一致时，会在 `checks.delivery` 中同时给出两个地区。规格未匹配时会指出页面当前选中的规格，便于一次复核。链接证据缺失时，`checks.link` 区分“未读到商品链接”和“读到的链接不是有效 https 地址”，并分别给出重新核价或 `verifyPrice` 的下一步。

提供 `purchase.quantity` 和 `purchase.unit` 后，系统会根据明确的包装量向上取整，并按实际购入数量计算单位价。质量和容量在同类单位间换算，质量支持克、千克、斤、市斤、两（1 斤按 500 克、1 两按 50 克），容量支持毫升、升，长度支持毫米、厘米、公分、米；按件计数的单位（件、个、台、套、张、块、条、瓶、盒、箱、提、桶等）在规格未标包装量时按一份规格一件计算，「2 张显卡」可单次给出包数与总价；件、个、套、台、只、支这类按商品件数计数的单位即使规格面板同时标注了「包装量：500g」也按一份规格一件计算，「2 件」不会因标注净含量停在单位不能换算；标注里出现读不出件数关系的量词时（如「48色/盒」按「支」采购）不按一份一件猜测，而是要求确认单件数量。缺少包装量或单位不兼容时，`checks.quantity` 直接说明是页面未标注单件容量、包装量读不出单件数量，还是与 `purchase.unit` 不能换算，并给出改用页面单位、按件计数或省略 purchase.unit 按整份规格购买的下一步；包装量写成「约500张」「500-600张」「每包500张」「500张左右」这类约数或区间时按读不出单件数量处理，并引用原标注要求确认。「500g/袋」「500张/包」这类单件标注按每件容量换算，「500张×3包」「2×500g」「500张/包×3包」「500张×20包/箱」「1件6瓶」「2包500张」「3支装500ml」这类组合包装（含不带分隔符的写法）按一份规格包含的总量换算；「500克(g)」「1.5L(升)」括号里的同类计量单位按同一单位读取，「500g(2袋)」「500g（2袋装）」「3包(500张)」的括号件数按组合包装换算，「整箱12瓶」「12瓶整箱」按一整箱读取，箱内数量与整箱数都可核对，「10斤/箱 5箱装」「500ml×24瓶/箱 2箱装」末尾用「N箱装」写购买箱数时同样按该箱数换算，「1箱/24瓶」「2箱/12瓶」按整箱数乘箱内件数读取，「500ml×24瓶；整箱装」分号后的整箱说明不改变箱内件数，「两袋装」「十二瓶」「一百二十抽×6包」这类汉语数字（含多位）按阿拉伯数字读取，规格前带商品名或浓度的「75%酒精500ml×24瓶」「维达120抽×6包」「3层加厚120抽×6包」按后面的包装量换算、前缀夹着件数或带约数说明时保持待确认，「2×500g/袋」按件数在前读取，件数在前、斜杠写整箱的「24×500ml/箱」「2×500g/提」按一整箱（或一提）若干份单件容量读取，「半斤」「一斤半」这类带半斤的写法按 0.5 斤或整数加半斤换算，「500g×2袋（赠品）」「12瓶（整箱装）」这类说明性括号去掉后照常换算，括号里复核外层件数的「500g×2袋（2袋/盒）」按一盒 2 袋换算、件数对不上时保持待确认，带赠品克数的写法保持待确认，同一包装量用不同单位或总量重复标注（如「500g」与「0.5kg」）视为一致并合并，净含量字段只复核单粒/单片剂量的「净含量：1.2g」与「规格：1.2g×100片/盒」同样只按详细一处读取，每粒剂量与盒内件数分两段写的「24粒/盒 0.25g/粒」按内容层衔接，装箱只写盒数的「0.25g×24粒」与「装箱：10盒」在内容件数外再套盒、箱，计量单位后的「装」只是说明，如「5斤装×2袋」「500ml装×6瓶」按标称量乘件数换算，听、坛与瓶、袋一样按可计数单位处理；规格面板把容量与包装件数拆成两个字段（如「数量：500张」「包装：3包」，或「数量：1件」「净含量：500g」）时按容量乘件数换算，也可用外层包装个数核对，`净重`、`容量` 字段与 `重量`、`包装` 一样参与包装量换算；全角数字与单位按半角读取。型号、尺码与电气参数写在包装量前后的「A4 500张/包 5包/箱」「A4 70g 500张/包」「M6×20 100个/盒」「M8×40 4.8级 200个/盒」「304不锈钢 M6×30 50个/盒」「一双装 260mm」「5米/卷 12V」按包装量换算，「4粒装」「5双装」按件数读取，按单只采购时一双/一对按两只/两个换算；箱内件数与每瓶容量分开写的「12瓶/箱 每瓶500ml」「每瓶500ml 12瓶/箱」「每箱12瓶 每瓶500ml」「500g×2袋 单袋500g」按件数乘容量换算。多层包装（如「500g/袋，2袋/盒，12盒/箱」「100抽/包×6包/提×4提/箱」「10片×3包×20袋/箱」「2.5kg/袋*4袋*5箱」「500ml×12瓶/箱（2箱）」「12瓶/箱 500ml」「2袋×500g×3箱」「共2kg（500g×2袋×2盒）」）按各层件数连乘、整箱收尾换算，抽纸层数（含单独写在中间或末尾的「20包/箱 3层 100抽」「100抽×24包 3层」）不参与件数；外层写在前面的「20包/箱 500张/包」「6提/箱×12卷/提」「8盒/箱 3袋/盒 500g」、箱内两层件数写在容量前的「12盒×2袋×500g/箱」按相邻两层的量词衔接还原内层件数，每层都带斜杠的「10片/包×3包/袋×20袋/箱」同样按层连乘，每层都是可计数单位的「100只/包×6包/提×4提/箱」按斜杠写明的上下层关系逐层换算，可按片、包、袋或箱核对，中间层与整箱同时出现时按容器大小排列（如「500ml×6提×4箱」「500g×2箱×12袋」），「整箱装12瓶500ml」的整箱说明不重复计箱，「1箱=500g×2袋」「一箱=12瓶×500ml」按右侧包装组成读取，末尾只写数量的「500g×2袋×12」按同一包装层继续相乘，末尾直接写外层件数的「10片/板 2板/盒 5盒」「500g/袋 2袋/盒 12盒」按该层数连乘，按多层包装的中间一层采购时（如按盒买「500g/袋，2袋/盒，12盒/箱」，或按包买「10片×3包×20袋/箱」、按提买「500g×2袋×6提/箱」）直接取该层在一份规格中的件数，「包」「袋」同时出现时按同名一层取件数，「1件装12瓶500ml」的「装」不影响件数；规格面板同时标注不同包装量时，`checks.quantity` 会列出冲突的两处标注，单位不能换算时列出页面可用的计量与包装单位，末尾只写乘数且读不出包装层的「500g*2*12」不再按一份一件放行。`purchase.sku` 的键值比对忽略全半角、空白、连字符和大小写，并把 `12G` 与 `12GB` 视为同一容量；型号写成 `RTX 3060` 或 `RTX3060` 均可匹配页面已选规格。

详细的任务依赖、实施顺序与验收步骤见 [商品推荐质量实施与验收计划](docs/recommendation-quality-plan.md)。

采购请求可设置 `purchase.required_title_terms`，在详情核价前要求列表标题包含所有指定词。匹配统一全半角和大小写，忽略空格与连字符，并按同一规则把 `12G` 与 `12GB` 视为一致。例如 `RTX 3060` 可匹配 `RTX3060`，但不会匹配 `RTX 3060 Ti` 或 `RTX 3060 Super`。不匹配的商品以 `purchase:missing_title_terms` 排除，并在 `evidence_reasons.title` 列出缺失的词。`verifyPrice` 直链核价执行同一初筛；已选规格已覆盖这些条件时不再因详情标题省略而排除，未覆盖时仍以该原因排除。列表初筛通过后，核价时还会用详情标题与已选规格再核对同一组条件；两者都未覆盖时商品留在待确认项，`checks.sku` 说明缺少的条件；详情页未读到标题时，措辞区分「未读到标题」与「标题不含条件」。列表或详情标题未读到时不会按条件不符排除，而是留给详情核价确认。这项初筛可能漏掉标题被截断的商品。目标型号、显存和可购资格仍以选中 SKU 及详情证据为准。

同一商品存在多款规格时，可用 `purchase.sku_option_prefix` 要求已选项文案以指定文字开头。例如 `多品牌RTX3060 12G随机发货`。淘宝只在规格面板中唯一匹配该行时尝试选中，并再次读取选中状态。该条件与 `purchase.sku` 同时核对。其他平台按实际读取的已选项检查此条件；在不支持按文案自动选择的平台传入该参数时，结果会说明该平台不支持并建议在详情页手动选择，不会静默忽略。

已有淘宝、京东或拼多多标准商品链接，或可解析为商品详情的抖音分享短链时，可以调用 `verifyPrice`。传入 `platform`、`productUrl` 和 `purchase`，复核当前规格、库存、配送及总价。结果返回 `products`、`purchase` 和 `excluded`。当链接打开的商品编号与输入一致时，链接本身作为已核实证据，单次调用即可返回可直接下单的 `purchase.choices`；适配器已判定链接不符时保留该排除结论，不会因商品编号一致改写成已核实。页面未读到商品编号时，链接证据记为未确认，并说明已从输入链接打开但无法确认与详情为同一商品，`pending[]` 会分别指出身份和链接的缺口。详情页没有提供商品链接时，保留调用方输入的标准链接，`purchase.choices[].product_url` 仍可直接打开下单，不会因详情缺字段丢掉链接。`purchase.coverage` 记录本次扫描 1 条、核价 1 次及完成状态；仍需复核时，`pending[]` 会带上阶段和下一步动作。使用 `productRef` 的旧调用仍返回原核价格式。

## **17. 技术决策记录（ADR）**

| 编号      | 决策                     | 原因             |
| ------- | ---------------------- | -------------- |
| ADR-001 | 优先使用控件树                | 降低视觉识别成本       |
| ADR-002 | 使用 uiautomator2 作为主要驱动 | 成熟、易于二次开发      |
| ADR-003 | 使用 Mobile MCP 快速验证     | 降低 Codex 接入成本  |
| ADR-004 | 使用 PaddleOCR 本地识别      | 减少视觉模型调用       |
| ADR-005 | 视觉模型仅作为兜底              | 控制 Token 消耗    |
| ADR-006 | 采用平台适配器模式              | 隔离不同电商 App 的差异 |
| ADR-007 | 提供业务级 MCP 接口           | 减少大模型交互次数      |
| ADR-008 | 使用 SQLite 本地存储         | 部署简单、支持缓存及去重   |
| ADR-009 | 优先使用 USB ADB           | 提高设备连接稳定性      |
| ADR-010 | 暂不自研 Android App       | 避免前期过度设计       |
| ADR-011 | 不依赖私有接口逆向              | 降低维护及合规风险      |
| ADR-012 | 默认只读操作                 | 避免未经授权的交易      |
| ADR-013 | macOS 端优先系统 Vision OCR | 免模型下载、识别中文快且带坐标 |

## **18. 多人协作开发规范**

本项目涉及设备操作、平台适配、业务服务与 Agent 集成多个模块，必须通过统一规范保证多人并行开发时的代码质量、接口稳定和数据安全。

### **18.1 分支策略**

| 分支             | 用途             | 规则                    |
| -------------- | -------------- | --------------------- |
| `main`         | 可发布版本          | 只接受合并请求，禁止直接提交，合并需通过 CI 和评审 |
| `develop`      | 日常集成分支         | 功能完成后合并到此分支，定期回归     |
| `feature/*`    | 功能开发           | 从 `develop` 拉出，完成后提 PR |
| `fix/*`        | 缺陷修复           | 从 `develop` 或 `main` 拉出 |
| `release/*`    | 发布准备           | 只做版本号和缺陷修复，不再加入新功能    |
| `hotfix/*`     | 线上紧急修复         | 从 `main` 拉出，修复后同时合回 `main` 与 `develop` |

分支命名建议：`feature/taobao-sku-verify`、`fix/ui-diff-timeout`，名称使用小写英文和短横线，禁止使用中文或空格。

### **18.2 提交信息规范**

采用 Conventional Commits 格式：

```
<type>(<scope>): <subject>
```

`type` 取值：`feat`、`fix`、`refactor`、`perf`、`test`、`docs`、`build`、`ci`、`chore`。

`scope` 与项目目录对应，便于追溯：

| scope       | 对应模块                  |
| ----------- | --------------------- |
| `core`      | 设备操作、控件树、状态管理         |
| `perception`| 无障碍、OCR、模板匹配、视觉兜底与多级降级编排 |
| `adapter`   | 平台适配器（需注明平台，如 `adapter/taobao`） |
| `service`   | 检索、解析、比价、去重           |
| `mcp`       | MCP 接口定义及 Server      |
| `model`     | 数据模型（Pydantic）          |
| `storage`   | 数据库、缓存、仓储             |
| `test`      | 测试与 fixtures            |

示例：`feat(adapter/jd): 支持自营标识与 PLUS 价格识别`。单个提交只做一件事，避免提交格式化、重命名与业务逻辑混合的巨型提交。

### **18.3 模块归属与改动边界**

| 模块                | 负责人 | 改动规则                       |
| ----------------- | --- | -------------------------- |
| `core/`、`perception/` | 设备层负责人 | 公共能力，改动必须评审，禁止各平台私自修改       |
| `adapters/<platform>` | 各平台负责人 | 只能修改自己负责的平台适配器；改动 `base.py` 需评审 |
| `services/`、`models/` | 业务负责人 | 数据模型与业务接口变更需同步更新文档并通知全体成员   |
| `mcp_server/`      | 集成负责人 | 接口签名一旦发布需保持向后兼容            |
| `storage/`         | 后端负责人 | 数据库表结构变更必须提供迁移脚本            |

新增平台或新增公共能力时，先确认归属，避免多人同时修改同一文件。公共代码（`core`、`base.py`、`models`）的修改需至少一位模块负责人参与评审。

### **18.4 接口契约变更流程**

`BaseShoppingAdapter`、MCP 工具接口、商品与 SKU 数据模型属于跨模块契约，变更必须遵循以下顺序：

1. 先在 README 或 ADR 中更新接口定义，说明变更原因与影响范围。
2. 新增字段优先给出默认值或允许为 `null`，保证旧实现不被破坏。
3. 破坏性变更（删除字段、修改必填项、修改方法签名）需在 PR 描述中明确标注 `BREAKING CHANGE`，并约定统一的适配时间点。
4. 所有平台适配器同步完成适配后，方可移除兼容代码。

不允许在没有文档记录的情况下私自扩展或修改契约字段。

### **18.5 代码规范**

- Python 代码遵循 PEP 8，使用 `ruff` 完成格式化和静态检查，使用 `mypy` 或等价工具进行类型检查。
- 公共函数和跨模块接口必须提供类型注解；数据结构统一使用 Pydantic 模型，禁止用裸 `dict` 在模块间传递业务数据。
- 命名统一：模块与函数使用 `snake_case`，类使用 `PascalCase`，常量使用 `UPPER_SNAKE_CASE`。
- 平台适配器只负责页面差异，不得在适配器中直接调用大模型或实现跨平台通用逻辑。
- 禁止提交调试用的 `print`、临时硬编码坐标、注释掉的代码和大段无用文件。
- 敏感信息（账号、Cookie、Token、设备序列号）不得写入代码库，统一通过环境变量或本地配置注入。

### **18.6 测试要求**

| 改动类型        | 最低测试要求                     |
| ----------- | -------------------------- |
| 新增平台适配器     | 提供控件树 fixtures 及解析单测，覆盖列表、详情、SKU |
| 修改 `core`/`perception` | 补充或更新对应单测，确保原有测试全部通过 |
| 修改数据模型或解析逻辑 | 增加正常数据、缺失字段、异常数据用例         |
| 修改 MCP 接口   | 更新接口测试，验证请求与返回结构           |
| 修复缺陷        | 先补一个能复现问题的测试，再修复           |

新增适配器须在 README 第 14 章测试矩阵中登记真机测试结果；未完成真机验证的功能不得合入 `main`。测试数据使用脱敏或模拟数据，不得提交真实用户商品截图与账号信息。

### **18.7 代码评审**

- 所有合并到 `develop` 和 `main` 的改动必须通过 PR，禁止直接推送。
- 每个 PR 至少一位评审人通过；涉及公共模块、接口契约、安全权限的改动需对应模块负责人评审。
- PR 描述需说明：改动目的、影响范围、测试方式、是否涉及契约变更。
- 评审重点：接口契约是否兼容、异常与降级路径是否完整、是否越权操作、是否存在敏感信息泄露、测试是否覆盖。
- 评审意见需在合并前解决，禁止以「后续再改」为由合入未完成的公共改动。

### **18.8 开发环境一致性**

- 统一使用 Python 3.11，依赖写入 `pyproject.toml` 并锁定版本，禁止个人随意升级核心依赖。
- 提交前运行 `pre-commit`（格式化、静态检查、提交信息校验），保证本地与 CI 结果一致。
- 本地配置使用 `.env` 或 `config.local.yaml`，并加入 `.gitignore`；仓库只保留 `config.example.yaml`。
- ADB、uiautomator2、PaddleOCR 等工具版本在团队内保持一致，真机测试记录设备型号、系统版本与工具版本，设备序列号等标识需脱敏。
- 新增依赖需在 PR 中说明用途和替代方案，避免引入重复能力或高维护成本库。

### **18.9 文档与决策记录**

- README 与代码同步更新：接口、目录、配置、测试矩阵发生变化时必须同步修改文档。
- 涉及架构选型、技术栈替换、安全策略调整的决策，按第 17 章格式新增 ADR，注明背景、方案、原因和影响。
- 重要讨论结论沉淀到文档或 ADR，不以聊天记录作为唯一依据。
- 新增平台适配器时，同时在 README 第 7 章平台差异表与第 11 章目录结构中登记。

### **18.10 安全协作要求**

- 严格遵守第 15 章只读检索原则，任何放开写操作（加购、下单、支付）的改动都必须经过负责人评审并记录 ADR。
- 引入第三方 MCP 或开源组件前，须审查源码与权限范围，并在 PR 中说明。
- 禁止将真实账号、支付信息、验证码截图提交到仓库或发送给外部服务。
- 发现安全风险或数据泄露时，立即停止相关改动并同步团队，不得私自处理。

### **18.11 PR 合并检查清单**

- [ ] 分支基于最新 `develop`，无冲突
- [ ] 提交信息符合规范，改动范围单一
- [ ] 代码通过格式化、静态检查和类型检查
- [ ] 新增或修改逻辑有对应测试且全部通过
- [ ] 接口契约变更已更新文档并标注影响范围
- [ ] 未提交敏感信息、调试代码和临时文件
- [ ] 涉及公共模块或安全权限的改动已由对应负责人评审
- [ ] 新增适配器已登记测试矩阵并完成真机验证

### **18.12 敏感信息脱敏规则**

开发、测试与文档记录中，以下信息必须脱敏，禁止以原文出现在仓库、日志、截图或对外共享内容中：

| 类别 | 示例 | 处理方式 |
| --- | --- | --- |
| 账号与身份 | 平台账号、昵称、手机号、邮箱、收货人 | 替换为 `<测试账号>` |
| 交易信息 | 订单号、支付信息、收货地址 | 不记录；必要时只保留统计值 |
| 凭据 | Cookie、Token、密码、密钥、会话 ID | 只通过环境变量或本地配置注入 |
| 设备标识 | 设备序列号、IMEI、Android ID、MAC、系统构建号 | 替换为 `<已脱敏>`；机型可泛化为「Android 13 测试机」 |
| 网络信息 | 内网 IP、主机名、代理地址 | 替换为 `<内网地址>` |
| 本机路径 | `/Users/<name>/...`、桌面截图路径 | 替换为 `<本地路径>` |
| 页面内容 | 含账号、地址、订单的商品截图 | 打码或改用模拟数据 |

脱敏约定：

- 文档与提交信息统一使用 `<已脱敏>`、`<测试账号>` 等占位符，不得保留原文后再标注「已删除」。
- 日志只记录平台、任务 ID、页码与统计值，不记录输入文本全文、链接查询参数与剪贴板内容。
- 截图仅用于本地排查，不提交仓库；对外共享前对状态栏、账号头像、订单信息打码。
- 提交前自查 `serial`、`token`、`cookie`、`/Users/`、`192.168.` 等关键词，确认无真实数据后再合入。

## **19. 最终方案总结**

### **MVP（最小可行产品）**

```
Codex
  └── Mobile MCP
        └── ADB
              └── Android 13
                    └── 电商 App
```

目标：以最低成本验证大模型操作手机及获取结构化数据的可行性。

### **正式版本**

```
Codex
  └── Shopping Skill
        └── Shopping MCP Server
              ├── 商品检索引擎
              ├── 平台适配器
              ├── SKU 验证
              ├── 价格计算
              ├── SQLite
              └── 统一设备操作层
                    ├── uiautomator2（主要驱动）
                    ├── PaddleOCR（文字补充）
                    ├── OpenCV（图像匹配）
                    └── Vision LLM（异常兜底）
                          └── ADB
                                └── Android 13
```

### **远期优化版本**

在实际性能测试证明有必要的情况下，再开发 Android 原生辅助服务，实现 AccessibilityService 事件监听、控件树增量同步、设备端数据预处理及持久通信，进一步降低操作延迟。

**最终技术路线：**

- 快速验证：Mobile MCP + Codex。
- 正式开发：uiautomator2 + Python + MCP。
- 数据感知：Accessibility 优先，OCR 补充，视觉模型兜底。
- 业务实现：平台适配器 + 确定性程序。
- 智能决策：Codex + Shopping Skill。
- 性能优化：结构化数据、增量同步、批量执行、本地缓存。

本项目最核心的设计理念是：

**让程序负责操作，让规则负责筛选，让大模型负责理解与决策。**

而不是让大模型像人一样反复观察手机屏幕、点击按钮和阅读商品信息。

目前最重要的前置工作，是在实际 Android 13 真机上验证各电商 App 的 Accessibility Tree 数据覆盖率，再根据测试结果确定正式版本的技术架构，避免在未经验证的技术假设上投入大量开发成本。
