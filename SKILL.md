---
name: mineru-ocr-merge
description: 合并MinerU首次OCR结果与PaddleOCR二次OCR结果，替换图片引用/LaTeX公式块，修复乱码文本
triggers:
  - MinerU OCR合并
  - 二次OCR合并
  - full.md合并
  - OCR结果合并
  - 合并OCR
---

# MinerU OCR 合并工具

将 MinerU 生成的首次 OCR 结果（full.md）与 PaddleOCR 二次 OCR 结果（2-OCR/）合并，生成完整的 `full_merged.md` 文件。

## 触发条件

当用户提供 MinerU 输出目录路径并要求合并 OCR 结果时使用此技能。

典型关键词：「合并OCR」「二次OCR合并」「full.md处理」「替换图片引用」

## 输入目录结构

MinerU 输出目录应包含以下文件：

```
<mineru_output_dir>/
├── full.md                              # MinerU 主体内容（含图片引用和LaTeX块）
├── images/                              # 未解析的图片文件
│   ├── <hash1>.jpg                      # 表格图片 → full.md中为 ![](images/xxx.jpg)
│   ├── <hash2>.jpg                      # 公式图片 → full.md中转为 $$...$$ LaTeX块
│   └── ...
├── 2-OCR/                               # 二次OCR结果
│   ├── <hash1>.jpg_by_PaddleOCR-VL-1.6.md
│   ├── <hash2>.jpg_by_PaddleOCR-VL-1.6.md
│   └── ...
├── *_content_list_v2.json               # MinerU 结构化内容（可选，用于公式映射和乱码检测）
└── *_origin.pdf                         # 原始PDF（可选，用于乱码修复）
```

## 执行步骤

### 1. 确认依赖环境

检查系统 Python 中是否安装了 PaddleOCR 和 managed Python 中是否有 pypdfium2：

```bash
"E:/Program Files/Python312/python.exe" -c "from paddleocr import PaddleOCR; print('PaddleOCR OK')"
"C:/Users/char/.workbuddy/binaries/python/envs/default/Scripts/python.exe" -c "import pypdfium2; print('pypdfium2 OK')"
```

- **PaddleOCR**：用于乱码文本修复（OCR裁剪区域）。安装在系统 Python `E:/Program Files/Python312/` 中。
- **pypdfium2**：用于从PDF裁剪指定区域。安装在 managed Python 中。
- 如果仅需图片引用和公式块替换（不需乱码修复），则 PaddleOCR 非必需。

### 2. 运行合并脚本

```bash
"C:/Users/char/.workbuddy/binaries/python/versions/3.13.12/python.exe" "<skill_dir>/scripts/merge_ocr.py" "<mineru_output_dir>"
```

可选参数：
- `--output PATH`：指定输出文件路径（默认 `<input_dir>/full_merged.md`）
- `--skip-garbled-fix`：跳过乱码文本检测和修复

### 3. 验证结果

检查输出文件 `full_merged.md`：
- 确认所有 `![](images/xxx.jpg)` 引用已被替换
- 确认所有 `$$...$$` LaTeX 公式块已被替换
- 确认无乱码文本残留
- 确认文档顺序与原始一致

## 处理逻辑详解

### 图片引用替换

full.md 中的 `![](images/xxx.jpg)` 会被替换为 `2-OCR/xxx.jpg_by_PaddleOCR-VL-1.6.md` 的内容。同时记录已被引用的图片文件名集合，供后续公式映射使用。

### LaTeX 公式块替换

MinerU 将部分公式图片转为 LaTeX `$$...$$` 块而非保留图片引用。替换策略：

1. **解析 content_list_v2.json**：JSON 顶层结构为 `list[page]`，每页是 `list[item]`，每个 item 有 `type`, `content`, `bbox`
2. **提取 equation_interline 条目**：`content.image_source.path` 指向公式图片路径，`content.math_content` 包含 LaTeX 文本
3. **映射匹配**：将 JSON 中的公式条目与 full.md 中的 `$$` 块通过归一化 LaTeX 文本对比进行匹配
4. **回退策略**：若 JSON 不可用或匹配失败，找出 images/ 中未被 `![]()` 引用的图片，按顺序匹配 `$$` 块

### 乱码文本修复

MinerU 对某些内联文本的 OCR 可能失败，产生含乱码 Unicode 字符的文本。修复流程：

1. 从 content_list_v2.json 检测含乱码字符的文本条目（包括嵌套在 `list` 类型 `content.list_items[].item_content[].content` 中的文本）
2. 获取其页面编号和 bbox 坐标
3. 用 pypdfium2 从原始 PDF 裁剪对应区域
4. 用 PaddleOCR 重新识别裁剪区域
5. 替换 full_merged.md 中的乱码文本（保留章节标题如"3.流动性风险："）

## 注意事项

- **null 字节**：full.md 可能包含 null 字节（MinerU 的 OCR 失败产物），脚本会自动清除
- **路径编码**：PaddleOCR 在 Windows 上无法读取含中文/括号的路径，脚本会自动复制到临时目录
- **PaddleOCR API 版本**：PaddleOCR 3.x API 与 2.x 不同，脚本自动适配两种 API
  - 3.x: `ocr.ocr()` 返回 `OCRResult` 对象，通过 `res.json['res']['rec_texts']` 提取文本
  - 2.x: 返回嵌套列表，通过 `result[page][line][1][0]` 提取文本
- **OCR 后缀**：默认匹配 `_by_PaddleOCR-VL-1.6.md`，如使用其他 OCR 引擎需修改脚本中的 `OCR_SUFFIX` 常量
- **公式匹配**：LaTeX 文本匹配使用归一化比较（去除空白），同时支持子串模糊匹配
- **乱码检测范围**：涵盖韩文、泰米尔文、缅甸文、埃塞俄比亚文、高棉文、泰文、天城文、日文等 Unicode 区间
