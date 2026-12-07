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

\#chatgpt-mermaid-\_r_5m4\_{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;font-size:14px;fill:rgb(255, 255, 255);}@keyframes edge-animation-frame{from{stroke-dashoffset:0;}}@keyframes dash{to{stroke-dashoffset:0;}}#chatgpt-mermaid-\_r_5m4\_ .edge-animation-slow{stroke-dasharray:9,5!important;stroke-dashoffset:900;animation:dash 50s linear infinite;stroke-linecap:round;}#chatgpt-mermaid-\_r_5m4\_ .edge-animation-fast{stroke-dasharray:9,5!important;stroke-dashoffset:900;animation:dash 20s linear infinite;stroke-linecap:round;}#chatgpt-mermaid-\_r_5m4\_ .error-icon{fill:rgba(255, 255, 255, 0.03137254901960784);}#chatgpt-mermaid-\_r_5m4\_ .error-text{fill:rgb(255, 255, 255);stroke:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_5m4\_ .edge-thickness-normal{stroke-width:1px;}#chatgpt-mermaid-\_r_5m4\_ .edge-thickness-thick{stroke-width:3.5px;}#chatgpt-mermaid-\_r_5m4\_ .edge-pattern-solid{stroke-dasharray:0;}#chatgpt-mermaid-\_r_5m4\_ .edge-thickness-invisible{stroke-width:0;fill:none;}#chatgpt-mermaid-\_r_5m4\_ .edge-pattern-dashed{stroke-dasharray:3;}#chatgpt-mermaid-\_r_5m4\_ .edge-pattern-dotted{stroke-dasharray:2;}#chatgpt-mermaid-\_r_5m4\_ .marker{fill:rgba(255, 249, 251, 0.4980392156862745);stroke:rgba(255, 249, 251, 0.4980392156862745);}#chatgpt-mermaid-\_r_5m4\_ .marker.cross{stroke:rgba(255, 249, 251, 0.4980392156862745);}#chatgpt-mermaid-\_r_5m4\_ svg{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;font-size:14px;}#chatgpt-mermaid-\_r_5m4\_ p{margin:0;}#chatgpt-mermaid-\_r_5m4\_ .label{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;color:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_5m4\_ .cluster-label text{fill:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_5m4\_ .cluster-label span{color:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_5m4\_ .cluster-label span p{background-color:transparent;}#chatgpt-mermaid-\_r_5m4\_ .label text,#chatgpt-mermaid-\_r_5m4\_ span{fill:rgb(255, 255, 255);color:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_5m4\_ .node rect,#chatgpt-mermaid-\_r_5m4\_ .node circle,#chatgpt-mermaid-\_r_5m4\_ .node ellipse,#chatgpt-mermaid-\_r_5m4\_ .node polygon,#chatgpt-mermaid-\_r_5m4\_ .node path{fill:rgb(29, 40, 61);stroke:rgb(31, 78, 148);stroke-width:1px;}#chatgpt-mermaid-\_r_5m4\_ .rough-node .label text,#chatgpt-mermaid-\_r_5m4\_ .node .label text,#chatgpt-mermaid-\_r_5m4\_ .image-shape .label,#chatgpt-mermaid-\_r_5m4\_ .icon-shape .label{text-anchor:middle;}#chatgpt-mermaid-\_r_5m4\_ .node .katex path{fill:#000;stroke:#000;stroke-width:1px;}#chatgpt-mermaid-\_r_5m4\_ .rough-node .label,#chatgpt-mermaid-\_r_5m4\_ .node .label,#chatgpt-mermaid-\_r_5m4\_ .image-shape .label,#chatgpt-mermaid-\_r_5m4\_ .icon-shape .label{text-align:center;}#chatgpt-mermaid-\_r_5m4\_ .node.clickable{cursor:pointer;}#chatgpt-mermaid-\_r_5m4\_ .root .anchor path{fill:rgba(255, 249, 251, 0.4980392156862745)!important;stroke-width:0;stroke:rgba(255, 249, 251, 0.4980392156862745);}#chatgpt-mermaid-\_r_5m4\_ .arrowheadPath{fill:rgba(255, 249, 251, 0.4980392156862745);}#chatgpt-mermaid-\_r_5m4\_ .edgePath .path{stroke:rgba(255, 249, 251, 0.4980392156862745);stroke-width:1px;}#chatgpt-mermaid-\_r_5m4\_ .flowchart-link{stroke:rgba(255, 249, 251, 0.4980392156862745);fill:none;}#chatgpt-mermaid-\_r_5m4\_ .edgeLabel{background-color:rgba(28, 23, 23, 1);text-align:center;}#chatgpt-mermaid-\_r_5m4\_ .edgeLabel p{background-color:rgba(28, 23, 23, 1);}#chatgpt-mermaid-\_r_5m4\_ .edgeLabel rect{opacity:0.5;background-color:rgba(28, 23, 23, 1);fill:rgba(28, 23, 23, 1);}#chatgpt-mermaid-\_r_5m4\_ .labelBkg{background-color:rgba(28, 23, 23, 0.5);}#chatgpt-mermaid-\_r_5m4\_ .cluster rect{fill:rgba(255, 255, 255, 0.03137254901960784);stroke:rgba(255, 255, 255, 0.082);stroke-width:1px;}#chatgpt-mermaid-\_r_5m4\_ .cluster text{fill:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_5m4\_ .cluster span{color:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_5m4\_ div.mermaidTooltip{position:absolute;text-align:center;max-width:200px;padding:2px;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;font-size:12px;background:rgba(255, 255, 255, 0.03137254901960784);border:1px solid rgba(255, 255, 255, 0.082);border-radius:2px;pointer-events:none;z-index:100;}#chatgpt-mermaid-\_r_5m4\_ .flowchartTitleText{text-anchor:middle;font-size:18px;fill:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_5m4\_ rect.text{fill:none;stroke-width:0;}#chatgpt-mermaid-\_r_5m4\_ .icon-shape,#chatgpt-mermaid-\_r_5m4\_ .image-shape{background-color:rgba(28, 23, 23, 1);text-align:center;}#chatgpt-mermaid-\_r_5m4\_ .icon-shape p,#chatgpt-mermaid-\_r_5m4\_ .image-shape p{background-color:rgba(28, 23, 23, 1);padding:2px;}#chatgpt-mermaid-\_r_5m4\_ .icon-shape .label rect,#chatgpt-mermaid-\_r_5m4\_ .image-shape .label rect{opacity:0.5;background-color:rgba(28, 23, 23, 1);fill:rgba(28, 23, 23, 1);}#chatgpt-mermaid-\_r_5m4\_ .label-icon{display:inline-block;height:1em;overflow:visible;vertical-align:-0.125em;}#chatgpt-mermaid-\_r_5m4\_ .node .label-icon path{fill:currentColor;stroke:revert;stroke-width:revert;}#chatgpt-mermaid-\_r_5m4\_ .node .neo-node{stroke:rgb(31, 78, 148);}#chatgpt-mermaid-\_r_5m4\_ [data-look="neo"].node rect,#chatgpt-mermaid-\_r_5m4\_ [data-look="neo"].cluster rect,#chatgpt-mermaid-\_r_5m4\_ [data-look="neo"].node polygon{stroke:url(#chatgpt-mermaid-\_r_5m4\_-gradient);filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_5m4\_ [data-look="neo"].swimlane.cluster rect{filter:none;}#chatgpt-mermaid-\_r_5m4\_ [data-look="neo"].node path{stroke:url(#chatgpt-mermaid-\_r_5m4\_-gradient);stroke-width:1px;}#chatgpt-mermaid-\_r_5m4\_ [data-look="neo"].node .outer-path{filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_5m4\_ [data-look="neo"].node .neo-line path{stroke:rgb(31, 78, 148);filter:none;}#chatgpt-mermaid-\_r_5m4\_ [data-look="neo"].node circle{stroke:url(#chatgpt-mermaid-\_r_5m4\_-gradient);filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_5m4\_ [data-look="neo"].node circle .state-start{fill:#000000;}#chatgpt-mermaid-\_r_5m4\_ [data-look="neo"].icon-shape .icon{fill:url(#chatgpt-mermaid-\_r_5m4\_-gradient);filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_5m4\_ [data-look="neo"].icon-shape .icon-neo path{stroke:url(#chatgpt-mermaid-\_r_5m4\_-gradient);filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_5m4\_ .node text{font-size:14px;font-weight:600;letter-spacing:normal;fill:rgb(153, 206, 255);}#chatgpt-mermaid-\_r_5m4\_ .edgeLabels text{font-size:13px;font-weight:600;letter-spacing:-0.08px;fill:rgb(153, 206, 255);}#chatgpt-mermaid-\_r_5m4\_ .node tspan[font-weight="normal"],#chatgpt-mermaid-\_r_5m4\_ .edgeLabels tspan[font-weight="normal"]{font-weight:600;}#chatgpt-mermaid-\_r_5m4\_ .edgeLabel .label rect{opacity:1;rx:13px;ry:13px;fill:rgb(0, 14, 26);stroke:rgb(26, 62, 95);stroke-width:1px;}#chatgpt-mermaid-\_r_5m4\_ .node rect,#chatgpt-mermaid-\_r_5m4\_ .node circle,#chatgpt-mermaid-\_r_5m4\_ .node ellipse,#chatgpt-mermaid-\_r_5m4\_ .node polygon,#chatgpt-mermaid-\_r_5m4\_ .node path{fill:rgb(0, 40, 77);stroke:rgba(255, 255, 255, 0.1);stroke-width:1px;}#chatgpt-mermaid-\_r_5m4\_ .node rect{rx:16px;ry:16px;}#chatgpt-mermaid-\_r_5m4\_ .mermaid-decision .label-container{fill:rgb(0, 14, 26);stroke:rgb(26, 62, 95);stroke-dasharray:2,2;}#chatgpt-mermaid-\_r_5m4\_ .edgePaths .flowchart-link{stroke:rgba(255, 249, 251, 0.498);stroke-width:1px;stroke-linecap:round;stroke-linejoin:round;}#chatgpt-mermaid-\_r_5m4\_ .marker{fill:rgba(255, 249, 251, 0.498);stroke:rgba(255, 249, 251, 0.498);}#chatgpt-mermaid-\_r_5m4\_ :root{--mermaid-font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;}用户自然语言需求Codex AgentShopping SkillShopping MCP Server任务调度与状态管理淘宝 Adapter京东 Adapter拼多多 Adapter闲鱼 Adapter统一设备操作层uiautomator2PaddleOCROpenCVVision LLMADBAndroid 13 真机SQLite商品筛选与比价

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

\#chatgpt-mermaid-\_r_5r7\_{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;font-size:14px;fill:rgb(255, 255, 255);}@keyframes edge-animation-frame{from{stroke-dashoffset:0;}}@keyframes dash{to{stroke-dashoffset:0;}}#chatgpt-mermaid-\_r_5r7\_ .edge-animation-slow{stroke-dasharray:9,5!important;stroke-dashoffset:900;animation:dash 50s linear infinite;stroke-linecap:round;}#chatgpt-mermaid-\_r_5r7\_ .edge-animation-fast{stroke-dasharray:9,5!important;stroke-dashoffset:900;animation:dash 20s linear infinite;stroke-linecap:round;}#chatgpt-mermaid-\_r_5r7\_ .error-icon{fill:rgba(255, 255, 255, 0.03137254901960784);}#chatgpt-mermaid-\_r_5r7\_ .error-text{fill:rgb(255, 255, 255);stroke:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_5r7\_ .edge-thickness-normal{stroke-width:1px;}#chatgpt-mermaid-\_r_5r7\_ .edge-thickness-thick{stroke-width:3.5px;}#chatgpt-mermaid-\_r_5r7\_ .edge-pattern-solid{stroke-dasharray:0;}#chatgpt-mermaid-\_r_5r7\_ .edge-thickness-invisible{stroke-width:0;fill:none;}#chatgpt-mermaid-\_r_5r7\_ .edge-pattern-dashed{stroke-dasharray:3;}#chatgpt-mermaid-\_r_5r7\_ .edge-pattern-dotted{stroke-dasharray:2;}#chatgpt-mermaid-\_r_5r7\_ .marker{fill:rgba(255, 249, 251, 0.4980392156862745);stroke:rgba(255, 249, 251, 0.4980392156862745);}#chatgpt-mermaid-\_r_5r7\_ .marker.cross{stroke:rgba(255, 249, 251, 0.4980392156862745);}#chatgpt-mermaid-\_r_5r7\_ svg{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;font-size:14px;}#chatgpt-mermaid-\_r_5r7\_ p{margin:0;}#chatgpt-mermaid-\_r_5r7\_ .label{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;color:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_5r7\_ .cluster-label text{fill:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_5r7\_ .cluster-label span{color:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_5r7\_ .cluster-label span p{background-color:transparent;}#chatgpt-mermaid-\_r_5r7\_ .label text,#chatgpt-mermaid-\_r_5r7\_ span{fill:rgb(255, 255, 255);color:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_5r7\_ .node rect,#chatgpt-mermaid-\_r_5r7\_ .node circle,#chatgpt-mermaid-\_r_5r7\_ .node ellipse,#chatgpt-mermaid-\_r_5r7\_ .node polygon,#chatgpt-mermaid-\_r_5r7\_ .node path{fill:rgb(29, 40, 61);stroke:rgb(31, 78, 148);stroke-width:1px;}#chatgpt-mermaid-\_r_5r7\_ .rough-node .label text,#chatgpt-mermaid-\_r_5r7\_ .node .label text,#chatgpt-mermaid-\_r_5r7\_ .image-shape .label,#chatgpt-mermaid-\_r_5r7\_ .icon-shape .label{text-anchor:middle;}#chatgpt-mermaid-\_r_5r7\_ .node .katex path{fill:#000;stroke:#000;stroke-width:1px;}#chatgpt-mermaid-\_r_5r7\_ .rough-node .label,#chatgpt-mermaid-\_r_5r7\_ .node .label,#chatgpt-mermaid-\_r_5r7\_ .image-shape .label,#chatgpt-mermaid-\_r_5r7\_ .icon-shape .label{text-align:center;}#chatgpt-mermaid-\_r_5r7\_ .node.clickable{cursor:pointer;}#chatgpt-mermaid-\_r_5r7\_ .root .anchor path{fill:rgba(255, 249, 251, 0.4980392156862745)!important;stroke-width:0;stroke:rgba(255, 249, 251, 0.4980392156862745);}#chatgpt-mermaid-\_r_5r7\_ .arrowheadPath{fill:rgba(255, 249, 251, 0.4980392156862745);}#chatgpt-mermaid-\_r_5r7\_ .edgePath .path{stroke:rgba(255, 249, 251, 0.4980392156862745);stroke-width:1px;}#chatgpt-mermaid-\_r_5r7\_ .flowchart-link{stroke:rgba(255, 249, 251, 0.4980392156862745);fill:none;}#chatgpt-mermaid-\_r_5r7\_ .edgeLabel{background-color:rgba(28, 23, 23, 1);text-align:center;}#chatgpt-mermaid-\_r_5r7\_ .edgeLabel p{background-color:rgba(28, 23, 23, 1);}#chatgpt-mermaid-\_r_5r7\_ .edgeLabel rect{opacity:0.5;background-color:rgba(28, 23, 23, 1);fill:rgba(28, 23, 23, 1);}#chatgpt-mermaid-\_r_5r7\_ .labelBkg{background-color:rgba(28, 23, 23, 0.5);}#chatgpt-mermaid-\_r_5r7\_ .cluster rect{fill:rgba(255, 255, 255, 0.03137254901960784);stroke:rgba(255, 255, 255, 0.082);stroke-width:1px;}#chatgpt-mermaid-\_r_5r7\_ .cluster text{fill:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_5r7\_ .cluster span{color:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_5r7\_ div.mermaidTooltip{position:absolute;text-align:center;max-width:200px;padding:2px;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;font-size:12px;background:rgba(255, 255, 255, 0.03137254901960784);border:1px solid rgba(255, 255, 255, 0.082);border-radius:2px;pointer-events:none;z-index:100;}#chatgpt-mermaid-\_r_5r7\_ .flowchartTitleText{text-anchor:middle;font-size:18px;fill:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_5r7\_ rect.text{fill:none;stroke-width:0;}#chatgpt-mermaid-\_r_5r7\_ .icon-shape,#chatgpt-mermaid-\_r_5r7\_ .image-shape{background-color:rgba(28, 23, 23, 1);text-align:center;}#chatgpt-mermaid-\_r_5r7\_ .icon-shape p,#chatgpt-mermaid-\_r_5r7\_ .image-shape p{background-color:rgba(28, 23, 23, 1);padding:2px;}#chatgpt-mermaid-\_r_5r7\_ .icon-shape .label rect,#chatgpt-mermaid-\_r_5r7\_ .image-shape .label rect{opacity:0.5;background-color:rgba(28, 23, 23, 1);fill:rgba(28, 23, 23, 1);}#chatgpt-mermaid-\_r_5r7\_ .label-icon{display:inline-block;height:1em;overflow:visible;vertical-align:-0.125em;}#chatgpt-mermaid-\_r_5r7\_ .node .label-icon path{fill:currentColor;stroke:revert;stroke-width:revert;}#chatgpt-mermaid-\_r_5r7\_ .node .neo-node{stroke:rgb(31, 78, 148);}#chatgpt-mermaid-\_r_5r7\_ [data-look="neo"].node rect,#chatgpt-mermaid-\_r_5r7\_ [data-look="neo"].cluster rect,#chatgpt-mermaid-\_r_5r7\_ [data-look="neo"].node polygon{stroke:url(#chatgpt-mermaid-\_r_5r7\_-gradient);filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_5r7\_ [data-look="neo"].swimlane.cluster rect{filter:none;}#chatgpt-mermaid-\_r_5r7\_ [data-look="neo"].node path{stroke:url(#chatgpt-mermaid-\_r_5r7\_-gradient);stroke-width:1px;}#chatgpt-mermaid-\_r_5r7\_ [data-look="neo"].node .outer-path{filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_5r7\_ [data-look="neo"].node .neo-line path{stroke:rgb(31, 78, 148);filter:none;}#chatgpt-mermaid-\_r_5r7\_ [data-look="neo"].node circle{stroke:url(#chatgpt-mermaid-\_r_5r7\_-gradient);filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_5r7\_ [data-look="neo"].node circle .state-start{fill:#000000;}#chatgpt-mermaid-\_r_5r7\_ [data-look="neo"].icon-shape .icon{fill:url(#chatgpt-mermaid-\_r_5r7\_-gradient);filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_5r7\_ [data-look="neo"].icon-shape .icon-neo path{stroke:url(#chatgpt-mermaid-\_r_5r7\_-gradient);filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_5r7\_ .node text{font-size:14px;font-weight:600;letter-spacing:normal;fill:rgb(153, 206, 255);}#chatgpt-mermaid-\_r_5r7\_ .edgeLabels text{font-size:13px;font-weight:600;letter-spacing:-0.08px;fill:rgb(153, 206, 255);}#chatgpt-mermaid-\_r_5r7\_ .node tspan[font-weight="normal"],#chatgpt-mermaid-\_r_5r7\_ .edgeLabels tspan[font-weight="normal"]{font-weight:600;}#chatgpt-mermaid-\_r_5r7\_ .edgeLabel .label rect{opacity:1;rx:13px;ry:13px;fill:rgb(0, 14, 26);stroke:rgb(26, 62, 95);stroke-width:1px;}#chatgpt-mermaid-\_r_5r7\_ .node rect,#chatgpt-mermaid-\_r_5r7\_ .node circle,#chatgpt-mermaid-\_r_5r7\_ .node ellipse,#chatgpt-mermaid-\_r_5r7\_ .node polygon,#chatgpt-mermaid-\_r_5r7\_ .node path{fill:rgb(0, 40, 77);stroke:rgba(255, 255, 255, 0.1);stroke-width:1px;}#chatgpt-mermaid-\_r_5r7\_ .node rect{rx:16px;ry:16px;}#chatgpt-mermaid-\_r_5r7\_ .mermaid-decision .label-container{fill:rgb(0, 14, 26);stroke:rgb(26, 62, 95);stroke-dasharray:2,2;}#chatgpt-mermaid-\_r_5r7\_ .edgePaths .flowchart-link{stroke:rgba(255, 249, 251, 0.498);stroke-width:1px;stroke-linecap:round;stroke-linejoin:round;}#chatgpt-mermaid-\_r_5r7\_ .marker{fill:rgba(255, 249, 251, 0.498);stroke:rgba(255, 249, 251, 0.498);}#chatgpt-mermaid-\_r_5r7\_ :root{--mermaid-font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;}获取截图大模型识别大模型决策执行点击或滑动

优化方案：

\#chatgpt-mermaid-\_r_5r8\_{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;font-size:14px;fill:rgb(255, 255, 255);}@keyframes edge-animation-frame{from{stroke-dashoffset:0;}}@keyframes dash{to{stroke-dashoffset:0;}}#chatgpt-mermaid-\_r_5r8\_ .edge-animation-slow{stroke-dasharray:9,5!important;stroke-dashoffset:900;animation:dash 50s linear infinite;stroke-linecap:round;}#chatgpt-mermaid-\_r_5r8\_ .edge-animation-fast{stroke-dasharray:9,5!important;stroke-dashoffset:900;animation:dash 20s linear infinite;stroke-linecap:round;}#chatgpt-mermaid-\_r_5r8\_ .error-icon{fill:rgba(255, 255, 255, 0.03137254901960784);}#chatgpt-mermaid-\_r_5r8\_ .error-text{fill:rgb(255, 255, 255);stroke:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_5r8\_ .edge-thickness-normal{stroke-width:1px;}#chatgpt-mermaid-\_r_5r8\_ .edge-thickness-thick{stroke-width:3.5px;}#chatgpt-mermaid-\_r_5r8\_ .edge-pattern-solid{stroke-dasharray:0;}#chatgpt-mermaid-\_r_5r8\_ .edge-thickness-invisible{stroke-width:0;fill:none;}#chatgpt-mermaid-\_r_5r8\_ .edge-pattern-dashed{stroke-dasharray:3;}#chatgpt-mermaid-\_r_5r8\_ .edge-pattern-dotted{stroke-dasharray:2;}#chatgpt-mermaid-\_r_5r8\_ .marker{fill:rgba(255, 249, 251, 0.4980392156862745);stroke:rgba(255, 249, 251, 0.4980392156862745);}#chatgpt-mermaid-\_r_5r8\_ .marker.cross{stroke:rgba(255, 249, 251, 0.4980392156862745);}#chatgpt-mermaid-\_r_5r8\_ svg{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;font-size:14px;}#chatgpt-mermaid-\_r_5r8\_ p{margin:0;}#chatgpt-mermaid-\_r_5r8\_ .label{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;color:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_5r8\_ .cluster-label text{fill:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_5r8\_ .cluster-label span{color:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_5r8\_ .cluster-label span p{background-color:transparent;}#chatgpt-mermaid-\_r_5r8\_ .label text,#chatgpt-mermaid-\_r_5r8\_ span{fill:rgb(255, 255, 255);color:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_5r8\_ .node rect,#chatgpt-mermaid-\_r_5r8\_ .node circle,#chatgpt-mermaid-\_r_5r8\_ .node ellipse,#chatgpt-mermaid-\_r_5r8\_ .node polygon,#chatgpt-mermaid-\_r_5r8\_ .node path{fill:rgb(29, 40, 61);stroke:rgb(31, 78, 148);stroke-width:1px;}#chatgpt-mermaid-\_r_5r8\_ .rough-node .label text,#chatgpt-mermaid-\_r_5r8\_ .node .label text,#chatgpt-mermaid-\_r_5r8\_ .image-shape .label,#chatgpt-mermaid-\_r_5r8\_ .icon-shape .label{text-anchor:middle;}#chatgpt-mermaid-\_r_5r8\_ .node .katex path{fill:#000;stroke:#000;stroke-width:1px;}#chatgpt-mermaid-\_r_5r8\_ .rough-node .label,#chatgpt-mermaid-\_r_5r8\_ .node .label,#chatgpt-mermaid-\_r_5r8\_ .image-shape .label,#chatgpt-mermaid-\_r_5r8\_ .icon-shape .label{text-align:center;}#chatgpt-mermaid-\_r_5r8\_ .node.clickable{cursor:pointer;}#chatgpt-mermaid-\_r_5r8\_ .root .anchor path{fill:rgba(255, 249, 251, 0.4980392156862745)!important;stroke-width:0;stroke:rgba(255, 249, 251, 0.4980392156862745);}#chatgpt-mermaid-\_r_5r8\_ .arrowheadPath{fill:rgba(255, 249, 251, 0.4980392156862745);}#chatgpt-mermaid-\_r_5r8\_ .edgePath .path{stroke:rgba(255, 249, 251, 0.4980392156862745);stroke-width:1px;}#chatgpt-mermaid-\_r_5r8\_ .flowchart-link{stroke:rgba(255, 249, 251, 0.4980392156862745);fill:none;}#chatgpt-mermaid-\_r_5r8\_ .edgeLabel{background-color:rgba(28, 23, 23, 1);text-align:center;}#chatgpt-mermaid-\_r_5r8\_ .edgeLabel p{background-color:rgba(28, 23, 23, 1);}#chatgpt-mermaid-\_r_5r8\_ .edgeLabel rect{opacity:0.5;background-color:rgba(28, 23, 23, 1);fill:rgba(28, 23, 23, 1);}#chatgpt-mermaid-\_r_5r8\_ .labelBkg{background-color:rgba(28, 23, 23, 0.5);}#chatgpt-mermaid-\_r_5r8\_ .cluster rect{fill:rgba(255, 255, 255, 0.03137254901960784);stroke:rgba(255, 255, 255, 0.082);stroke-width:1px;}#chatgpt-mermaid-\_r_5r8\_ .cluster text{fill:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_5r8\_ .cluster span{color:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_5r8\_ div.mermaidTooltip{position:absolute;text-align:center;max-width:200px;padding:2px;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;font-size:12px;background:rgba(255, 255, 255, 0.03137254901960784);border:1px solid rgba(255, 255, 255, 0.082);border-radius:2px;pointer-events:none;z-index:100;}#chatgpt-mermaid-\_r_5r8\_ .flowchartTitleText{text-anchor:middle;font-size:18px;fill:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_5r8\_ rect.text{fill:none;stroke-width:0;}#chatgpt-mermaid-\_r_5r8\_ .icon-shape,#chatgpt-mermaid-\_r_5r8\_ .image-shape{background-color:rgba(28, 23, 23, 1);text-align:center;}#chatgpt-mermaid-\_r_5r8\_ .icon-shape p,#chatgpt-mermaid-\_r_5r8\_ .image-shape p{background-color:rgba(28, 23, 23, 1);padding:2px;}#chatgpt-mermaid-\_r_5r8\_ .icon-shape .label rect,#chatgpt-mermaid-\_r_5r8\_ .image-shape .label rect{opacity:0.5;background-color:rgba(28, 23, 23, 1);fill:rgba(28, 23, 23, 1);}#chatgpt-mermaid-\_r_5r8\_ .label-icon{display:inline-block;height:1em;overflow:visible;vertical-align:-0.125em;}#chatgpt-mermaid-\_r_5r8\_ .node .label-icon path{fill:currentColor;stroke:revert;stroke-width:revert;}#chatgpt-mermaid-\_r_5r8\_ .node .neo-node{stroke:rgb(31, 78, 148);}#chatgpt-mermaid-\_r_5r8\_ [data-look="neo"].node rect,#chatgpt-mermaid-\_r_5r8\_ [data-look="neo"].cluster rect,#chatgpt-mermaid-\_r_5r8\_ [data-look="neo"].node polygon{stroke:url(#chatgpt-mermaid-\_r_5r8\_-gradient);filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_5r8\_ [data-look="neo"].swimlane.cluster rect{filter:none;}#chatgpt-mermaid-\_r_5r8\_ [data-look="neo"].node path{stroke:url(#chatgpt-mermaid-\_r_5r8\_-gradient);stroke-width:1px;}#chatgpt-mermaid-\_r_5r8\_ [data-look="neo"].node .outer-path{filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_5r8\_ [data-look="neo"].node .neo-line path{stroke:rgb(31, 78, 148);filter:none;}#chatgpt-mermaid-\_r_5r8\_ [data-look="neo"].node circle{stroke:url(#chatgpt-mermaid-\_r_5r8\_-gradient);filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_5r8\_ [data-look="neo"].node circle .state-start{fill:#000000;}#chatgpt-mermaid-\_r_5r8\_ [data-look="neo"].icon-shape .icon{fill:url(#chatgpt-mermaid-\_r_5r8\_-gradient);filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_5r8\_ [data-look="neo"].icon-shape .icon-neo path{stroke:url(#chatgpt-mermaid-\_r_5r8\_-gradient);filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_5r8\_ .node text{font-size:14px;font-weight:600;letter-spacing:normal;fill:rgb(153, 206, 255);}#chatgpt-mermaid-\_r_5r8\_ .edgeLabels text{font-size:13px;font-weight:600;letter-spacing:-0.08px;fill:rgb(153, 206, 255);}#chatgpt-mermaid-\_r_5r8\_ .node tspan[font-weight="normal"],#chatgpt-mermaid-\_r_5r8\_ .edgeLabels tspan[font-weight="normal"]{font-weight:600;}#chatgpt-mermaid-\_r_5r8\_ .edgeLabel .label rect{opacity:1;rx:13px;ry:13px;fill:rgb(0, 14, 26);stroke:rgb(26, 62, 95);stroke-width:1px;}#chatgpt-mermaid-\_r_5r8\_ .node rect,#chatgpt-mermaid-\_r_5r8\_ .node circle,#chatgpt-mermaid-\_r_5r8\_ .node ellipse,#chatgpt-mermaid-\_r_5r8\_ .node polygon,#chatgpt-mermaid-\_r_5r8\_ .node path{fill:rgb(0, 40, 77);stroke:rgba(255, 255, 255, 0.1);stroke-width:1px;}#chatgpt-mermaid-\_r_5r8\_ .node rect{rx:16px;ry:16px;}#chatgpt-mermaid-\_r_5r8\_ .mermaid-decision .label-container{fill:rgb(0, 14, 26);stroke:rgb(26, 62, 95);stroke-dasharray:2,2;}#chatgpt-mermaid-\_r_5r8\_ .edgePaths .flowchart-link{stroke:rgba(255, 249, 251, 0.498);stroke-width:1px;stroke-linecap:round;stroke-linejoin:round;}#chatgpt-mermaid-\_r_5r8\_ .marker{fill:rgba(255, 249, 251, 0.498);stroke:rgba(255, 249, 251, 0.498);}#chatgpt-mermaid-\_r_5r8\_ :root{--mermaid-font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;}大模型生成检索策略程序批量执行读取结构化控件树本地解析商品本地筛选与去重检索完成?返回结构化商品结果大模型综合评价否是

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
    productRef: string,
    skuRef: string
  ): PriceResult;

  compareProducts(
    params: CompareParams
  ): CompareResult;
}
```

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

Codex 负责生成检索参数，MCP Server 负责执行完整的检索任务。

## **10. 任务执行流程**

\#chatgpt-mermaid-\_r_5tc\_{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;font-size:14px;fill:rgb(255, 255, 255);}@keyframes edge-animation-frame{from{stroke-dashoffset:0;}}@keyframes dash{to{stroke-dashoffset:0;}}#chatgpt-mermaid-\_r_5tc\_ .edge-animation-slow{stroke-dasharray:9,5!important;stroke-dashoffset:900;animation:dash 50s linear infinite;stroke-linecap:round;}#chatgpt-mermaid-\_r_5tc\_ .edge-animation-fast{stroke-dasharray:9,5!important;stroke-dashoffset:900;animation:dash 20s linear infinite;stroke-linecap:round;}#chatgpt-mermaid-\_r_5tc\_ .error-icon{fill:rgba(255, 255, 255, 0.03137254901960784);}#chatgpt-mermaid-\_r_5tc\_ .error-text{fill:rgb(255, 255, 255);stroke:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_5tc\_ .edge-thickness-normal{stroke-width:1px;}#chatgpt-mermaid-\_r_5tc\_ .edge-thickness-thick{stroke-width:3.5px;}#chatgpt-mermaid-\_r_5tc\_ .edge-pattern-solid{stroke-dasharray:0;}#chatgpt-mermaid-\_r_5tc\_ .edge-thickness-invisible{stroke-width:0;fill:none;}#chatgpt-mermaid-\_r_5tc\_ .edge-pattern-dashed{stroke-dasharray:3;}#chatgpt-mermaid-\_r_5tc\_ .edge-pattern-dotted{stroke-dasharray:2;}#chatgpt-mermaid-\_r_5tc\_ .marker{fill:rgba(255, 249, 251, 0.4980392156862745);stroke:rgba(255, 249, 251, 0.4980392156862745);}#chatgpt-mermaid-\_r_5tc\_ .marker.cross{stroke:rgba(255, 249, 251, 0.4980392156862745);}#chatgpt-mermaid-\_r_5tc\_ svg{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;font-size:14px;}#chatgpt-mermaid-\_r_5tc\_ p{margin:0;}#chatgpt-mermaid-\_r_5tc\_ .label{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;color:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_5tc\_ .cluster-label text{fill:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_5tc\_ .cluster-label span{color:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_5tc\_ .cluster-label span p{background-color:transparent;}#chatgpt-mermaid-\_r_5tc\_ .label text,#chatgpt-mermaid-\_r_5tc\_ span{fill:rgb(255, 255, 255);color:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_5tc\_ .node rect,#chatgpt-mermaid-\_r_5tc\_ .node circle,#chatgpt-mermaid-\_r_5tc\_ .node ellipse,#chatgpt-mermaid-\_r_5tc\_ .node polygon,#chatgpt-mermaid-\_r_5tc\_ .node path{fill:rgb(29, 40, 61);stroke:rgb(31, 78, 148);stroke-width:1px;}#chatgpt-mermaid-\_r_5tc\_ .rough-node .label text,#chatgpt-mermaid-\_r_5tc\_ .node .label text,#chatgpt-mermaid-\_r_5tc\_ .image-shape .label,#chatgpt-mermaid-\_r_5tc\_ .icon-shape .label{text-anchor:middle;}#chatgpt-mermaid-\_r_5tc\_ .node .katex path{fill:#000;stroke:#000;stroke-width:1px;}#chatgpt-mermaid-\_r_5tc\_ .rough-node .label,#chatgpt-mermaid-\_r_5tc\_ .node .label,#chatgpt-mermaid-\_r_5tc\_ .image-shape .label,#chatgpt-mermaid-\_r_5tc\_ .icon-shape .label{text-align:center;}#chatgpt-mermaid-\_r_5tc\_ .node.clickable{cursor:pointer;}#chatgpt-mermaid-\_r_5tc\_ .root .anchor path{fill:rgba(255, 249, 251, 0.4980392156862745)!important;stroke-width:0;stroke:rgba(255, 249, 251, 0.4980392156862745);}#chatgpt-mermaid-\_r_5tc\_ .arrowheadPath{fill:rgba(255, 249, 251, 0.4980392156862745);}#chatgpt-mermaid-\_r_5tc\_ .edgePath .path{stroke:rgba(255, 249, 251, 0.4980392156862745);stroke-width:1px;}#chatgpt-mermaid-\_r_5tc\_ .flowchart-link{stroke:rgba(255, 249, 251, 0.4980392156862745);fill:none;}#chatgpt-mermaid-\_r_5tc\_ .edgeLabel{background-color:rgba(28, 23, 23, 1);text-align:center;}#chatgpt-mermaid-\_r_5tc\_ .edgeLabel p{background-color:rgba(28, 23, 23, 1);}#chatgpt-mermaid-\_r_5tc\_ .edgeLabel rect{opacity:0.5;background-color:rgba(28, 23, 23, 1);fill:rgba(28, 23, 23, 1);}#chatgpt-mermaid-\_r_5tc\_ .labelBkg{background-color:rgba(28, 23, 23, 0.5);}#chatgpt-mermaid-\_r_5tc\_ .cluster rect{fill:rgba(255, 255, 255, 0.03137254901960784);stroke:rgba(255, 255, 255, 0.082);stroke-width:1px;}#chatgpt-mermaid-\_r_5tc\_ .cluster text{fill:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_5tc\_ .cluster span{color:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_5tc\_ div.mermaidTooltip{position:absolute;text-align:center;max-width:200px;padding:2px;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;font-size:12px;background:rgba(255, 255, 255, 0.03137254901960784);border:1px solid rgba(255, 255, 255, 0.082);border-radius:2px;pointer-events:none;z-index:100;}#chatgpt-mermaid-\_r_5tc\_ .flowchartTitleText{text-anchor:middle;font-size:18px;fill:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_5tc\_ rect.text{fill:none;stroke-width:0;}#chatgpt-mermaid-\_r_5tc\_ .icon-shape,#chatgpt-mermaid-\_r_5tc\_ .image-shape{background-color:rgba(28, 23, 23, 1);text-align:center;}#chatgpt-mermaid-\_r_5tc\_ .icon-shape p,#chatgpt-mermaid-\_r_5tc\_ .image-shape p{background-color:rgba(28, 23, 23, 1);padding:2px;}#chatgpt-mermaid-\_r_5tc\_ .icon-shape .label rect,#chatgpt-mermaid-\_r_5tc\_ .image-shape .label rect{opacity:0.5;background-color:rgba(28, 23, 23, 1);fill:rgba(28, 23, 23, 1);}#chatgpt-mermaid-\_r_5tc\_ .label-icon{display:inline-block;height:1em;overflow:visible;vertical-align:-0.125em;}#chatgpt-mermaid-\_r_5tc\_ .node .label-icon path{fill:currentColor;stroke:revert;stroke-width:revert;}#chatgpt-mermaid-\_r_5tc\_ .node .neo-node{stroke:rgb(31, 78, 148);}#chatgpt-mermaid-\_r_5tc\_ [data-look="neo"].node rect,#chatgpt-mermaid-\_r_5tc\_ [data-look="neo"].cluster rect,#chatgpt-mermaid-\_r_5tc\_ [data-look="neo"].node polygon{stroke:url(#chatgpt-mermaid-\_r_5tc\_-gradient);filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_5tc\_ [data-look="neo"].swimlane.cluster rect{filter:none;}#chatgpt-mermaid-\_r_5tc\_ [data-look="neo"].node path{stroke:url(#chatgpt-mermaid-\_r_5tc\_-gradient);stroke-width:1px;}#chatgpt-mermaid-\_r_5tc\_ [data-look="neo"].node .outer-path{filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_5tc\_ [data-look="neo"].node .neo-line path{stroke:rgb(31, 78, 148);filter:none;}#chatgpt-mermaid-\_r_5tc\_ [data-look="neo"].node circle{stroke:url(#chatgpt-mermaid-\_r_5tc\_-gradient);filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_5tc\_ [data-look="neo"].node circle .state-start{fill:#000000;}#chatgpt-mermaid-\_r_5tc\_ [data-look="neo"].icon-shape .icon{fill:url(#chatgpt-mermaid-\_r_5tc\_-gradient);filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_5tc\_ [data-look="neo"].icon-shape .icon-neo path{stroke:url(#chatgpt-mermaid-\_r_5tc\_-gradient);filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_5tc\_ .node text{font-size:14px;font-weight:600;letter-spacing:normal;fill:rgb(153, 206, 255);}#chatgpt-mermaid-\_r_5tc\_ .edgeLabels text{font-size:13px;font-weight:600;letter-spacing:-0.08px;fill:rgb(153, 206, 255);}#chatgpt-mermaid-\_r_5tc\_ .node tspan[font-weight="normal"],#chatgpt-mermaid-\_r_5tc\_ .edgeLabels tspan[font-weight="normal"]{font-weight:600;}#chatgpt-mermaid-\_r_5tc\_ .edgeLabel .label rect{opacity:1;rx:13px;ry:13px;fill:rgb(0, 14, 26);stroke:rgb(26, 62, 95);stroke-width:1px;}#chatgpt-mermaid-\_r_5tc\_ .node rect,#chatgpt-mermaid-\_r_5tc\_ .node circle,#chatgpt-mermaid-\_r_5tc\_ .node ellipse,#chatgpt-mermaid-\_r_5tc\_ .node polygon,#chatgpt-mermaid-\_r_5tc\_ .node path{fill:rgb(0, 40, 77);stroke:rgba(255, 255, 255, 0.1);stroke-width:1px;}#chatgpt-mermaid-\_r_5tc\_ .node rect{rx:16px;ry:16px;}#chatgpt-mermaid-\_r_5tc\_ .mermaid-decision .label-container{fill:rgb(0, 14, 26);stroke:rgb(26, 62, 95);stroke-dasharray:2,2;}#chatgpt-mermaid-\_r_5tc\_ .edgePaths .flowchart-link{stroke:rgba(255, 249, 251, 0.498);stroke-width:1px;stroke-linecap:round;stroke-linejoin:round;}#chatgpt-mermaid-\_r_5tc\_ .marker{fill:rgba(255, 249, 251, 0.498);stroke:rgba(255, 249, 251, 0.498);}#chatgpt-mermaid-\_r_5tc\_ :root{--mermaid-font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;}接收用户需求解析商品检索条件选择电商平台启动目标 App执行关键词搜索应用筛选条件批量读取商品列表本地初步筛选商品去重进入候选商品详情验证 SKU验证实际价格是否满足条件保存商品数据记录排除原因是否完成检索跨平台比较生成最终推荐结果是否否是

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
│   ├── device.py
│   ├── adb.py
│   ├── ui_tree.py
│   ├── ui_diff.py
│   ├── selector.py
│   ├── action.py
│   ├── state.py
│   └── recovery.py
│
├── perception/
│   ├── accessibility.py
│   ├── ocr.py
│   ├── template_match.py
│   └── vision.py
│
├── adapters/
│   ├── base.py
│   ├── taobao.py
│   ├── jd.py
│   ├── pdd.py
│   ├── xianyu.py
│   └── douyin.py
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

```
import uiautomator2 as u2d = u2.connect()print(d.info)
```

获取控件树：

```
xml = d.dump_hierarchy(compressed=True)print(xml)
```

启动淘宝：

```
d.app_start("com.taobao.taobao")
```

点击控件：

```
d(text="搜索").click()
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
| 手机锁屏     | 暂停任务，等待设备恢复     |
| 页面加载超时   | 等待并有限次数重试       |
| 控件不存在    | 重新获取控件树         |
| 控件引用失效   | 更新页面版本和节点映射     |
| 控件树信息缺失  | 降级到本地 OCR       |
| 固定图标无法识别 | 使用 OpenCV 模板匹配  |
| 未知页面     | 降级到视觉模型         |
| 广告及普通弹窗  | 根据明确的关闭控件处理     |
| 商品重复     | 根据商品 ID、链接及指纹去重 |
| 商品价格变化   | 重新验证指定 SKU      |
| App 意外退出 | 恢复应用及任务状态       |
| 验证码、安全验证 | 暂停任务，人工接管       |
| 多次执行失败   | 终止当前任务并记录日志     |

### **13.1 状态机设计**

\#chatgpt-mermaid-\_r_604\_{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;font-size:14px;fill:rgb(255, 255, 255);}@keyframes edge-animation-frame{from{stroke-dashoffset:0;}}@keyframes dash{to{stroke-dashoffset:0;}}#chatgpt-mermaid-\_r_604\_ .edge-animation-slow{stroke-dasharray:9,5!important;stroke-dashoffset:900;animation:dash 50s linear infinite;stroke-linecap:round;}#chatgpt-mermaid-\_r_604\_ .edge-animation-fast{stroke-dasharray:9,5!important;stroke-dashoffset:900;animation:dash 20s linear infinite;stroke-linecap:round;}#chatgpt-mermaid-\_r_604\_ .error-icon{fill:rgba(255, 255, 255, 0.03137254901960784);}#chatgpt-mermaid-\_r_604\_ .error-text{fill:rgb(255, 255, 255);stroke:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_604\_ .edge-thickness-normal{stroke-width:1px;}#chatgpt-mermaid-\_r_604\_ .edge-thickness-thick{stroke-width:3.5px;}#chatgpt-mermaid-\_r_604\_ .edge-pattern-solid{stroke-dasharray:0;}#chatgpt-mermaid-\_r_604\_ .edge-thickness-invisible{stroke-width:0;fill:none;}#chatgpt-mermaid-\_r_604\_ .edge-pattern-dashed{stroke-dasharray:3;}#chatgpt-mermaid-\_r_604\_ .edge-pattern-dotted{stroke-dasharray:2;}#chatgpt-mermaid-\_r_604\_ .marker{fill:rgba(255, 249, 251, 0.4980392156862745);stroke:rgba(255, 249, 251, 0.4980392156862745);}#chatgpt-mermaid-\_r_604\_ .marker.cross{stroke:rgba(255, 249, 251, 0.4980392156862745);}#chatgpt-mermaid-\_r_604\_ svg{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;font-size:14px;}#chatgpt-mermaid-\_r_604\_ p{margin:0;}#chatgpt-mermaid-\_r_604\_ defs [id$="-barbEnd"]{fill:rgba(255, 249, 251, 0.4980392156862745);stroke:rgba(255, 249, 251, 0.4980392156862745);}#chatgpt-mermaid-\_r_604\_ g.stateGroup text{fill:rgb(31, 78, 148);stroke:none;font-size:10px;}#chatgpt-mermaid-\_r_604\_ g.stateGroup text{fill:rgb(255, 255, 255);stroke:none;font-size:10px;}#chatgpt-mermaid-\_r_604\_ g.stateGroup .state-title{font-weight:bolder;fill:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_604\_ g.stateGroup rect{fill:rgb(29, 40, 61);stroke:rgb(31, 78, 148);}#chatgpt-mermaid-\_r_604\_ g.stateGroup line{stroke:rgba(255, 249, 251, 0.4980392156862745);stroke-width:1;}#chatgpt-mermaid-\_r_604\_ .transition{stroke:rgba(255, 249, 251, 0.4980392156862745);stroke-width:1;fill:none;}#chatgpt-mermaid-\_r_604\_ .stateGroup .composit{fill:transparent;border-bottom:1px;}#chatgpt-mermaid-\_r_604\_ .stateGroup .alt-composit{fill:#e0e0e0;border-bottom:1px;}#chatgpt-mermaid-\_r_604\_ .state-note{stroke:rgb(58, 132, 63);fill:rgba(255, 255, 255, 0.03137254901960784);}#chatgpt-mermaid-\_r_604\_ .state-note text{fill:rgb(255, 255, 255);stroke:none;font-size:10px;}#chatgpt-mermaid-\_r_604\_ .stateLabel .box{stroke:none;stroke-width:0;fill:rgb(29, 40, 61);opacity:0.5;}#chatgpt-mermaid-\_r_604\_ .edgeLabel .label rect{fill:rgb(29, 40, 61);opacity:0.5;}#chatgpt-mermaid-\_r_604\_ .edgeLabel{background-color:rgba(28, 23, 23, 1);text-align:center;}#chatgpt-mermaid-\_r_604\_ .edgeLabel p{background-color:rgba(28, 23, 23, 1);}#chatgpt-mermaid-\_r_604\_ .edgeLabel rect{opacity:0.5;background-color:rgba(28, 23, 23, 1);fill:rgba(28, 23, 23, 1);}#chatgpt-mermaid-\_r_604\_ .edgeLabel .label text{fill:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_604\_ .label div .edgeLabel{color:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_604\_ .stateLabel text{fill:rgb(255, 255, 255);font-size:10px;font-weight:bold;}#chatgpt-mermaid-\_r_604\_ .node circle.state-start{fill:rgba(255, 249, 251, 0.4980392156862745);stroke:rgba(255, 249, 251, 0.4980392156862745);}#chatgpt-mermaid-\_r_604\_ .node .fork-join{fill:rgba(255, 249, 251, 0.4980392156862745);stroke:rgba(255, 249, 251, 0.4980392156862745);}#chatgpt-mermaid-\_r_604\_ .node circle.state-end{fill:rgb(31, 78, 148);stroke:transparent;stroke-width:1.5;}#chatgpt-mermaid-\_r_604\_ .end-state-inner{fill:transparent;stroke-width:1.5;}#chatgpt-mermaid-\_r_604\_ .node rect{fill:rgb(29, 40, 61);stroke:rgb(31, 78, 148);stroke-width:1px;}#chatgpt-mermaid-\_r_604\_ .node polygon{fill:rgb(29, 40, 61);stroke:rgb(31, 78, 148);stroke-width:1px;}#chatgpt-mermaid-\_r_604\_ [id$="-barbEnd"]{fill:rgba(255, 249, 251, 0.4980392156862745);}#chatgpt-mermaid-\_r_604\_ .statediagram-cluster rect{fill:rgb(29, 40, 61);stroke:rgb(31, 78, 148);stroke-width:1px;}#chatgpt-mermaid-\_r_604\_ .cluster-label,#chatgpt-mermaid-\_r_604\_ .nodeLabel{color:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_604\_ .statediagram-cluster rect.outer{rx:5px;ry:5px;}#chatgpt-mermaid-\_r_604\_ .statediagram-state .divider{stroke:rgb(31, 78, 148);}#chatgpt-mermaid-\_r_604\_ .statediagram-state .title-state{rx:5px;ry:5px;}#chatgpt-mermaid-\_r_604\_ .statediagram-cluster.statediagram-cluster .inner{fill:transparent;}#chatgpt-mermaid-\_r_604\_ .statediagram-cluster.statediagram-cluster-alt .inner{fill:rgba(255, 255, 255, 0.03137254901960784);}#chatgpt-mermaid-\_r_604\_ .statediagram-cluster .inner{rx:0;ry:0;}#chatgpt-mermaid-\_r_604\_ .statediagram-state rect.basic{rx:5px;ry:5px;}#chatgpt-mermaid-\_r_604\_ .statediagram-state rect.divider{stroke-dasharray:10,10;fill:rgba(255, 255, 255, 0.03137254901960784);}#chatgpt-mermaid-\_r_604\_ .note-edge{stroke-dasharray:5;}#chatgpt-mermaid-\_r_604\_ .statediagram-note rect{fill:rgba(255, 255, 255, 0.03137254901960784);stroke:rgb(58, 132, 63);stroke-width:1px;rx:0;ry:0;}#chatgpt-mermaid-\_r_604\_ .statediagram-note rect{fill:rgba(255, 255, 255, 0.03137254901960784);stroke:rgb(58, 132, 63);stroke-width:1px;rx:0;ry:0;}#chatgpt-mermaid-\_r_604\_ .statediagram-note text{fill:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_604\_ .statediagram-note .nodeLabel{color:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_604\_ .statediagram .edgeLabel{color:red;}#chatgpt-mermaid-\_r_604\_ [id$="-dependencyStart"],#chatgpt-mermaid-\_r_604\_ [id$="-dependencyEnd"]{fill:rgba(255, 249, 251, 0.4980392156862745);stroke:rgba(255, 249, 251, 0.4980392156862745);stroke-width:1;}#chatgpt-mermaid-\_r_604\_ .statediagramTitleText{text-anchor:middle;font-size:18px;fill:rgb(255, 255, 255);}#chatgpt-mermaid-\_r_604\_ [data-look="neo"].statediagram-cluster rect{fill:rgb(29, 40, 61);stroke:url(#chatgpt-mermaid-\_r_604\_-gradient);stroke-width:1;}#chatgpt-mermaid-\_r_604\_ [data-look="neo"].statediagram-cluster rect.outer{rx:5px;ry:5px;filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_604\_ .node .neo-node{stroke:rgb(31, 78, 148);}#chatgpt-mermaid-\_r_604\_ [data-look="neo"].node rect,#chatgpt-mermaid-\_r_604\_ [data-look="neo"].cluster rect,#chatgpt-mermaid-\_r_604\_ [data-look="neo"].node polygon{stroke:url(#chatgpt-mermaid-\_r_604\_-gradient);filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_604\_ [data-look="neo"].swimlane.cluster rect{filter:none;}#chatgpt-mermaid-\_r_604\_ [data-look="neo"].node path{stroke:url(#chatgpt-mermaid-\_r_604\_-gradient);stroke-width:1px;}#chatgpt-mermaid-\_r_604\_ [data-look="neo"].node .outer-path{filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_604\_ [data-look="neo"].node .neo-line path{stroke:rgb(31, 78, 148);filter:none;}#chatgpt-mermaid-\_r_604\_ [data-look="neo"].node circle{stroke:url(#chatgpt-mermaid-\_r_604\_-gradient);filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_604\_ [data-look="neo"].node circle .state-start{fill:#000000;}#chatgpt-mermaid-\_r_604\_ [data-look="neo"].icon-shape .icon{fill:url(#chatgpt-mermaid-\_r_604\_-gradient);filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_604\_ [data-look="neo"].icon-shape .icon-neo path{stroke:url(#chatgpt-mermaid-\_r_604\_-gradient);filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_604\_ :root{--mermaid-font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;}IdleLaunchingSearchingCollectingVerifyingCompletedRecoveringManualRequiredFailed

系统需要保存任务进度，避免发生异常后从头开始检索。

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

| 测试项目   | 淘宝 | 京东 | 拼多多 | 闲鱼 |
| ------ | -- | -- | --- | -- |
| App 启动 | 待测 | 待测 | 待测  | 待测 |
| 中文搜索   | 待测 | 待测 | 待测  | 待测 |
| 商品列表读取 | 待测 | 待测 | 待测  | 待测 |
| 商品标题读取 | 待测 | 待测 | 待测  | 待测 |
| 商品价格读取 | 待测 | 待测 | 待测  | 待测 |
| 自动翻页   | 待测 | 待测 | 待测  | 待测 |
| 商品详情读取 | 待测 | 待测 | 待测  | 待测 |
| SKU 选择 | 待测 | 待测 | 待测  | 按需 |
| 实际价格验证 | 待测 | 待测 | 待测  | 待测 |
| 商品链接提取 | 待测 | 待测 | 待测  | 待测 |
| OCR 降级 | 待测 | 待测 | 待测  | 待测 |
| 异常恢复   | 待测 | 待测 | 待测  | 待测 |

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

## **18. 最终方案总结**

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
