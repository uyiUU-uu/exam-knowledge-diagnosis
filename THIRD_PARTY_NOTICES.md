# 第三方组件与许可声明

《基于知识图谱的考后薄弱知识点定位系统》V1.0 在开发与运行中使用了以下第三方组件。
各组件的著作权归相应权利人所有，使用与再分发时请核对所用版本的许可文件。

## 一、运行时依赖（Python）

| 组件 | 版本区间 | 许可 | 用途 |
| --- | --- | --- | --- |
| PyTorch (torch) | >=2.0.0,<3.0.0 | BSD-3-Clause | 认知诊断模型的训练与推理 |
| NumPy | >=1.24.0,<3.0.0 | BSD-3-Clause | 数值计算、知识图谱邻接矩阵 |
| pandas | >=2.0.0,<3.1.0 | BSD-3-Clause | 成绩单解析与统计 |
| FastAPI | >=0.100.0,<0.142.0 | MIT | 后端 Web 框架与接口文档 |
| Pydantic | >=2,<3 | MIT | 请求数据建模与校验 |
| Uvicorn | >=0.22.0,<0.53.0 | BSD-3-Clause | ASGI 服务器 |
| python-dotenv | >=1.0.0,<2.0.0 | BSD-3-Clause | 读取 .env 配置 |
| python-multipart | >=0.0.6,<0.1.0 | Apache-2.0 | 表单与文件上传解析 |
| openpyxl | >=3.1.0,<3.2.0 | MIT | Excel 成绩单导入导出 |
| Pillow | >=10.0,<13.0 | HPND（PIL 许可） | 图片读取、扫描件处理 |
| reportlab | >=4.0,<5.0 | BSD-3-Clause | 打印答题模板（PDF）生成 |
| pypdfium2 | >=4.0,<6.0 | Apache-2.0 / BSD-3-Clause（内含 PDFium，BSD-3-Clause） | PDF 渲染与文本解析 |
| opencv-python-headless | >=4.10,<5.0 | Apache-2.0（OpenCV），MIT（Python 绑定） | 涂卡定位、透视校正 |
| qrcode | >=7.4,<9.0 | BSD-3-Clause | 答题模板二维码定位标记 |

## 二、开发与测试依赖

| 组件 | 许可 | 用途 |
| --- | --- | --- |
| pytest | MIT | Python 单元测试与集成测试 |
| HTTPX | BSD-3-Clause | 测试客户端请求 |
| Requests | Apache-2.0 | 扫描测试中拦截外部请求 |
| Node.js | MIT 及随附组件各自的许可 | 执行前端 JavaScript 测试 |

## 三、前端组件

| 组件 | 版本 | 许可 | 用途 |
| --- | --- | --- | --- |
| Apache ECharts | 5.4.3（`frontend/vendor/echarts.min.js`） | Apache-2.0 | 掌握度雷达图、热力图、分布图表 |

仓库内的构建文件与 npm 的 echarts@5.4.3 发布包 dist/echarts.min.js 逐字节一致。
ECharts 许可全文见 `frontend/vendor/LICENSE`（含子组件说明），d3.js 的许可见 `frontend/vendor/licenses/LICENSE-d3`。署名声明见 `frontend/vendor/NOTICE`。浏览器构建文件保留了文件头部的 ASF 声明。

## 四、字体与图形资源

| 资源 | 许可 | 用途 |
| --- | --- | --- |
| STSong-Light（CID 字体名） | 由 PDF 阅读环境提供字形，仓库不分发字体文件 | 答题模板 PDF 中的中文字体 |
| 界面图形 | 界面样式与内联 SVG | 界面图标与装饰 |

## 五、使用约定

1. Python 组件由安装工具获取。仓库随附 ECharts 浏览器构建文件及其许可与署名。
2. 若需再分发本软件，请一并保留本声明及上述组件的许可声明。
3. 核心诊断在本机运行，未接入生成式模型。该描述仅指运行功能。
