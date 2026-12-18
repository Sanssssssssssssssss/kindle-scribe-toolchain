# 第三方来源

发布包只包含本项目代码、文档及下述 MIT 适配器。软件、模型和其他仓库在安装时单独取得，固定版本记录在 `dependencies.lock.json`。

| 组件 | 来源 | 许可与用途 |
|---|---|---|
| 轻量漫画适配器 | [mangaloader-epub-postprocess](https://github.com/Sanssssssssssssssss/mangaloader-epub-postprocess) | MIT；`vendor/copymanga/LICENSE` 与 provenance 记录随源码保留 |
| 漫画工具接口 | [manga-loader-skill](https://github.com/Sanssssssssssssssss/manga-loader-skill) | MIT；离线 Python 调用修复保存在 patches |
| 旧 EPUB 超分接口 | [MangaEpubAutomation](https://github.com/Sanssssssssssssssss/MangaEpubAutomation) | MIT；可选 legacy 后端 |
| KCC | [ciromattia/kcc](https://github.com/ciromattia/kcc) | ISC；固定版式与 PDF 转换 |
| KindleUnpack | [kevinhendricks/KindleUnpack](https://github.com/kevinhendricks/KindleUnpack) | GPLv3；原生结构与目录校验 |
| Waifu2x NCNN Vulkan | [nihui/waifu2x-ncnn-vulkan](https://github.com/nihui/waifu2x-ncnn-vulkan) | MIT；可选 2× 超分，安装时校验下载摘要 |
| Real-CUGAN NCNN Vulkan | [nihui/realcugan-ncnn-vulkan](https://github.com/nihui/realcugan-ncnn-vulkan) | MIT，外部引擎与 Pro 模型 |
| Real-ESRGAN NCNN Vulkan | [xinntao/Real-ESRGAN](https://github.com/xinntao/Real-ESRGAN) | 上游项目 BSD-3-Clause，外部程序与 animevideov3 权重按下载包许可 |
| urllib3 | [urllib3/urllib3](https://github.com/urllib3/urllib3) | MIT，图片下载连接池 |
| PyMuPDF Lite | [pymupdf-lite](https://pypi.org/project/pymupdf-lite/) | AGPL-3.0 或 Artifex 商业许可，外部安装，用于桌面 PDF 和验证 |
| 7-Zip | [ip7z/7zip](https://github.com/ip7z/7zip) | 按上游所附许可；安装便携解包程序，校验归档和引导程序摘要 |
| KC++ | [uiu8/kc-ivy](https://github.com/uiu8/kc-ivy) | MIT；仅用于已有设备执行环境 |
| Calibre | [calibre-ebook.com](https://calibre-ebook.com) | 外部安装；MTP、书库与元数据能力 |
| KindleGen | 用户已有的安装 | 外部安装；原生编译，不随本项目分发 |

各外部组件以其仓库或安装包附带许可为准。本项目不分发漫画、账号凭据、浏览器资料或受保护书籍。
