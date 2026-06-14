#!/usr/bin/env python3
"""
MinerU OCR Merge Tool
合并MinerU首次OCR结果与PaddleOCR二次OCR结果，生成完整的markdown文件。

功能：
1. 替换 ![](images/xxx.jpg) 图片引用为2-OCR目录中对应的md内容
2. 替换 $$...$$ LaTeX公式块为2-OCR目录中对应的md内容（通过content_list_v2.json映射）
3. 检测并修复乱码文本（使用PaddleOCR对PDF对应区域重新识别）

用法：
    python merge_ocr.py <mineru_output_dir> [--output OUTPUT] [--skip-garbled-fix]
"""

import os
import sys
import re
import json
import shutil
import tempfile
import argparse
from pathlib import Path
from typing import Optional, Dict, List, Tuple


# ============================================================
# Constants
# ============================================================

# PaddleOCR result file naming pattern (adjust if using different OCR engine)
OCR_SUFFIX = "_by_PaddleOCR-VL-1.6.md"

# Unicode ranges for garbled text detection (characters unlikely in Chinese financial documents)
GARBLED_RANGES = [
    (0xAC00, 0xD7AF),   # Korean syllables
    (0x0B80, 0x0BFF),   # Tamil
    (0x1000, 0x109F),   # Myanmar
    (0x1200, 0x137F),   # Ethiopic
    (0x1780, 0x17FF),   # Khmer
    (0x0E00, 0x0E7F),   # Thai
    (0x0900, 0x097F),   # Devanagari
    (0x3040, 0x309F),   # Hiragana
    (0x30A0, 0x30FF),   # Katakana
    (0x0C00, 0x0C7F),   # Telugu
    (0x0A80, 0x0AFF),   # Gujarati
    (0xA800, 0xA82F),   # Syloti Nagri
    (0x1900, 0x194F),   # Limbu
    (0x1950, 0x197F),   # Tai Le
]


# ============================================================
# File Discovery
# ============================================================

def find_files(work_dir: str) -> Dict[str, str]:
    """Find required files in the MinerU output directory."""
    files = {}

    # full.md (required)
    full_md = os.path.join(work_dir, 'full.md')
    if not os.path.exists(full_md):
        raise FileNotFoundError(f"full.md not found in {work_dir}")
    files['full_md'] = full_md

    # images/ directory (required)
    images_dir = os.path.join(work_dir, 'images')
    if not os.path.exists(images_dir):
        raise FileNotFoundError(f"images/ directory not found in {work_dir}")
    files['images_dir'] = images_dir

    # 2-OCR/ directory (required)
    ocr_dir = os.path.join(work_dir, '2-OCR')
    if not os.path.exists(ocr_dir):
        raise FileNotFoundError(f"2-OCR/ directory not found in {work_dir}")
    files['ocr_dir'] = ocr_dir

    # content_list_v2.json (optional, for formula mapping & garbled text detection)
    for f in os.listdir(work_dir):
        if f.endswith('_content_list_v2.json'):
            files['content_list_json'] = os.path.join(work_dir, f)
            break

    # Origin PDF (optional, for garbled text fix)
    for f in os.listdir(work_dir):
        if f.endswith('_origin.pdf'):
            files['origin_pdf'] = os.path.join(work_dir, f)
            break

    return files


def find_ocr_file(ocr_dir: str, img_name: str) -> Optional[str]:
    """Find the OCR result file for a given image name in the 2-OCR directory.

    Handles various naming conventions:
      - images/6b25e4039...jpg -> 2-OCR/6b25e4039...jpg_by_PaddleOCR-VL-1.6.md
      - images/72df8cfb...jpg -> 2-OCR/72df8cfb...jpg_by_PaddleOCR-VL-1.6.md
    """
    # Direct match with standard suffix
    ocr_file = os.path.join(ocr_dir, img_name + OCR_SUFFIX)
    if os.path.exists(ocr_file):
        return ocr_file

    # Try with .jpg extension if img_name doesn't have it
    if not img_name.lower().endswith(('.jpg', '.jpeg', '.png')):
        ocr_file = os.path.join(ocr_dir, img_name + '.jpg' + OCR_SUFFIX)
        if os.path.exists(ocr_file):
            return ocr_file

    # Prefix match: find any file in 2-OCR that starts with img_name's stem
    img_prefix = img_name.split('.')[0]  # Remove extension for prefix matching
    if os.path.isdir(ocr_dir):
        for f in os.listdir(ocr_dir):
            if f.startswith(img_prefix) and f.endswith('.md'):
                return os.path.join(ocr_dir, f)

    return None


# ============================================================
# Step 1: Read and Clean
# ============================================================

def read_and_clean(filepath: str) -> str:
    """Read full.md as binary, remove null bytes, decode as UTF-8."""
    with open(filepath, 'rb') as f:
        raw = f.read()

    null_count = raw.count(b'\x00')
    if null_count > 0:
        print(f"  [INFO] Removed {null_count} null bytes from full.md")

    raw_clean = raw.replace(b'\x00', b'')
    return raw_clean.decode('utf-8')


# ============================================================
# Step 2: Replace Image References
# ============================================================

def replace_image_references(content: str, ocr_dir: str) -> Tuple[str, int, set]:
    """Replace ![](images/xxx.jpg) with corresponding 2-OCR md content.

    Returns (content, count, referenced_images) where referenced_images
    is the set of image filenames that were referenced in full.md.
    """
    count = 0
    referenced_images = set()

    def replacer(match):
        nonlocal count
        img_name = match.group(1)  # e.g., "6b25e4039...jpg"
        referenced_images.add(img_name)
        ocr_file = find_ocr_file(ocr_dir, img_name)

        if ocr_file:
            with open(ocr_file, 'r', encoding='utf-8') as f:
                ocr_content = f.read().strip()
            count += 1
            print(f"  [REPLACE] Image: {img_name[:24]}... -> OCR content ({len(ocr_content)} chars)")
            return ocr_content
        else:
            print(f"  [WARN] OCR file not found for image: {img_name[:40]}...")
            return match.group(0)  # Keep original

    img_pattern = r'!\[\]\(images/([^)]+)\)'
    content = re.sub(img_pattern, replacer, content)

    return content, count, referenced_images


# ============================================================
# Step 3: Replace LaTeX Blocks
# ============================================================

def parse_content_list_json(content_list_path: Optional[str]) -> List[Dict]:
    """Parse content_list_v2.json and return list of items with page info.

    JSON structure:
      - Top level: list of pages (each page is a list of items)
      - Each item: dict with 'type', 'content', 'bbox'
      - equation_interline items have content.image_source.path pointing to the image
      - list items may contain garbled text in content.list_items[].item_content[].content
    """
    if not content_list_path or not os.path.exists(content_list_path):
        return []

    with open(content_list_path, 'r', encoding='utf-8') as f:
        data = json.load(f)

    items = []
    if isinstance(data, list):
        for page_idx, page in enumerate(data):
            if not isinstance(page, list):
                continue
            for item in page:
                if isinstance(item, dict):
                    item['_page_idx'] = page_idx
                    items.append(item)
    elif isinstance(data, dict):
        # Handle dict-based structure (older format)
        for page_idx, (page_key, page) in enumerate(sorted(data.items())):
            if isinstance(page, list):
                for item in page:
                    if isinstance(item, dict):
                        item['_page_idx'] = page_idx
                        items.append(item)

    return items


def find_equation_mappings(items: List[Dict], ocr_dir: str) -> List[Dict]:
    """Build equation-to-OCR mappings using content_list_v2.json.

    For each equation_interline item:
      - Extract image path from content.image_source.path
      - Map to corresponding 2-OCR file
      - Store math_content for matching with $$ blocks in full.md
    """
    mappings = []

    for item in items:
        if item.get('type') != 'equation_interline':
            continue

        content = item.get('content', {})
        if not isinstance(content, dict):
            continue

        # Extract image path
        img_src = content.get('image_source', {})
        if isinstance(img_src, dict):
            img_path = img_src.get('path', '')
        else:
            img_path = str(img_src) if img_src else ''

        if not img_path:
            continue

        # img_path is like "images/72df8cfb6deacffb3e56e3c116138bdc1..."
        # Extract the filename
        img_name = os.path.basename(img_path)

        # Also try the full relative path prefix
        # Sometimes the path in JSON matches the filename in 2-OCR/ directly

        # Get math content for matching
        math_content = content.get('math_content', '')

        # Find corresponding OCR file
        ocr_file = find_ocr_file(ocr_dir, img_name)
        if not ocr_file:
            # Try with just the hash prefix (without extension)
            img_stem = img_name.split('.')[0]
            ocr_file = find_ocr_file(ocr_dir, img_stem)

        if ocr_file:
            with open(ocr_file, 'r', encoding='utf-8') as f:
                ocr_content = f.read().strip()
            mappings.append({
                'img_name': img_name,
                'img_path': img_path,
                'latex': math_content,
                'ocr_content': ocr_content,
                'page_idx': item.get('_page_idx', -1),
                'bbox': item.get('bbox', []),
            })
            print(f"  [MAP] Equation: {img_name[:30]}... -> OCR ({len(ocr_content)} chars)")
        else:
            print(f"  [WARN] OCR file not found for equation image: {img_name[:40]}...")

    return mappings


def find_unreferenced_image_mappings(images_dir: str, ocr_dir: str,
                                      referenced_images: set) -> List[Dict]:
    """Find images not referenced via ![]() in full.md and map them to OCR files.

    These are typically formula images that MinerU converted to LaTeX blocks.
    Used as fallback when content_list_v2.json is not available.
    """
    mappings = []

    if not os.path.isdir(images_dir):
        return mappings

    for f in sorted(os.listdir(images_dir)):
        if not f.lower().endswith(('.jpg', '.jpeg', '.png')):
            continue
        if f in referenced_images:
            continue

        ocr_file = find_ocr_file(ocr_dir, f)
        if ocr_file:
            with open(ocr_file, 'r', encoding='utf-8') as f_io:
                ocr_content = f_io.read().strip()
            mappings.append({
                'img_name': f,
                'ocr_content': ocr_content,
            })
            print(f"  [MAP] Unreferenced image (fallback): {f[:30]}... -> OCR ({len(ocr_content)} chars)")

    return mappings


def replace_latex_blocks(content: str, json_mappings: List[Dict],
                         fallback_mappings: List[Dict]) -> Tuple[str, int]:
    """Replace $$...$$ LaTeX blocks with OCR content.

    Strategy:
    1. For each $$ block in content, try to match with json_mappings using
       normalized LaTeX text comparison
    2. If no match, use fallback_mappings in order (match $$ blocks sequentially
       to unreferenced images)
    """
    if not json_mappings and not fallback_mappings:
        return content, 0

    count = 0
    lines = content.split('\n')
    result_lines = []
    i = 0

    used_json = set()  # Track used json_mappings by index
    fallback_idx = 0   # Track next fallback mapping to use

    while i < len(lines):
        line = lines[i].strip()

        if line == '$$':
            # Found start of LaTeX block
            block_start = i
            formula_lines = []
            i += 1

            while i < len(lines) and lines[i].strip() != '$$':
                formula_lines.append(lines[i])
                i += 1

            if i < len(lines):
                # Found closing $$
                formula_text = '\n'.join(formula_lines)
                matched_content = None

                # Try matching with json_mappings (normalized text comparison)
                for midx, mapping in enumerate(json_mappings):
                    if midx in used_json:
                        continue

                    norm_formula = re.sub(r'\s+', '', formula_text)
                    norm_latex = re.sub(r'\s+', '', mapping['latex'])

                    # Exact match after normalization
                    if norm_formula == norm_latex:
                        matched_content = mapping['ocr_content']
                        used_json.add(midx)
                        break

                    # Fuzzy: check if one contains the other (>20 chars to avoid false matches)
                    if len(norm_latex) > 20 and (norm_latex in norm_formula or norm_formula in norm_latex):
                        matched_content = mapping['ocr_content']
                        used_json.add(midx)
                        break

                # Fallback: use unreferenced image mappings in order
                if matched_content is None and fallback_idx < len(fallback_mappings):
                    matched_content = fallback_mappings[fallback_idx]['ocr_content']
                    fallback_idx += 1

                if matched_content:
                    result_lines.append(matched_content)
                    count += 1
                    print(f"  [REPLACE] LaTeX block (line {block_start+1}) -> OCR content")
                else:
                    # No match found, keep original
                    result_lines.append('$$')
                    result_lines.extend(formula_lines)
                    result_lines.append('$$')

                i += 1  # Skip closing $$
            else:
                # No closing $$ found, keep original
                result_lines.append('$$')
                result_lines.extend(formula_lines)
        else:
            result_lines.append(lines[i])
            i += 1

    return '\n'.join(result_lines), count


# ============================================================
# Step 4: Fix Garbled Text
# ============================================================

def is_garbled_char(ch: str) -> bool:
    """Check if a character is likely a garbled OCR artifact."""
    cp = ord(ch)
    for start, end in GARBLED_RANGES:
        if start <= cp <= end:
            return True
    return False


def has_garbled_text(text: str, threshold: float = 0.015) -> bool:
    """Check if text contains garbled characters above a threshold ratio."""
    if not text.strip():
        return False

    meaningful_chars = [ch for ch in text if not ch.isspace()]
    if not meaningful_chars:
        return False

    garbled_count = sum(1 for ch in meaningful_chars if is_garbled_char(ch))
    ratio = garbled_count / len(meaningful_chars)
    return ratio >= threshold


def find_garbled_regions(items: List[Dict]) -> List[Dict]:
    """Find garbled text regions from parsed content_list_v2.json items.

    Searches through all item types, including nested list items.
    Returns list of dicts with page_idx, bbox, and garbled text info.
    """
    garbled_regions = []

    for item in items:
        item_type = item.get('type', '')
        page_idx = item.get('_page_idx', -1)
        bbox = item.get('bbox', [])

        # Check top-level text (for 'text' type items)
        text = item.get('text', '')
        if text and has_garbled_text(text):
            garbled_regions.append({
                'page_idx': page_idx,
                'bbox': bbox,
                'original_text': text,
                'item_type': item_type,
            })
            preview = text[:60].replace('\n', ' ')
            print(f"  [GARBLED] Found on page {page_idx+1} (type={item_type}): {preview}...")
            continue

        # Check nested content in 'list' type items
        if item_type == 'list':
            content = item.get('content', {})
            if not isinstance(content, dict):
                continue
            list_items = content.get('list_items', [])
            for li in list_items:
                for ci in li.get('item_content', []):
                    # The garbled text may be under 'content' key (not 'text')
                    ci_text = ci.get('text', '') or ci.get('content', '')
                    if ci_text and has_garbled_text(ci_text):
                        garbled_regions.append({
                            'page_idx': page_idx,
                            'bbox': bbox,
                            'original_text': ci_text,
                            'item_type': item_type,
                        })
                        preview = ci_text[:60].replace('\n', ' ')
                        print(f"  [GARBLED] Found on page {page_idx+1} (type={item_type}/list_item): {preview}...")
                        break

    return garbled_regions


def run_paddleocr(img_path: str, lang: str = 'ch',
                  paddleocr_python: Optional[str] = None) -> Optional[List[str]]:
    """Run PaddleOCR on an image, handling both 2.x and 3.x APIs.

    Args:
        img_path: Path to the image file to OCR
        lang: Language for OCR (default: 'ch' for Chinese)
        paddleocr_python: Optional path to Python interpreter that has PaddleOCR installed.
                         If not specified, tries current interpreter first, then common paths.

    Returns a list of recognized text lines, or None on failure.
    """
    # Determine which Python has PaddleOCR
    python_cmd = _find_paddleocr_python(paddleocr_python)
    if python_cmd is None:
        print("  [ERROR] PaddleOCR not installed in any available Python, cannot perform OCR")
        return None

    # If current Python has PaddleOCR, run directly
    try:
        from paddleocr import PaddleOCR
        return _run_paddleocr_direct(img_path, lang)
    except ImportError:
        pass

    # Fall back to running via subprocess with the Python that has PaddleOCR
    return _run_paddleocr_subprocess(python_cmd, img_path, lang)


def _find_paddleocr_python(explicit_path: Optional[str] = None) -> Optional[str]:
    """Find a Python interpreter that has PaddleOCR installed."""
    candidates = []

    if explicit_path:
        candidates.append(explicit_path)

    # Current interpreter
    candidates.append(sys.executable)

    # Common system Python paths on Windows
    common_paths = [
        r'E:\Program Files\Python312\python.exe',
        r'C:\Python312\python.exe',
        r'E:\Program Files\Python311\python.exe',
        r'C:\Python311\python.exe',
    ]
    candidates.extend(common_paths)

    for python_path in candidates:
        if not os.path.isfile(python_path):
            continue
        try:
            import subprocess
            result = subprocess.run(
                [python_path, '-c', 'from paddleocr import PaddleOCR; print("OK")'],
                capture_output=True, text=True, timeout=30,
                encoding='utf-8', errors='replace',
            )
            if result.returncode == 0 and 'OK' in result.stdout:
                return python_path
        except (subprocess.TimeoutExpired, OSError):
            continue

    return None


def _run_paddleocr_direct(img_path: str, lang: str) -> Optional[List[str]]:
    """Run PaddleOCR directly in the current process."""

    # Handle path encoding issues on Windows
    temp_path = None
    actual_path = img_path
    try:
        img_path.encode('ascii')
    except UnicodeEncodeError:
        temp_dir = tempfile.mkdtemp(prefix='ocr_merge_')
        ext = os.path.splitext(img_path)[1]
        temp_path = os.path.join(temp_dir, f'temp_img{ext}')
        shutil.copy2(img_path, temp_path)
        actual_path = temp_path

    try:
        from paddleocr import PaddleOCR

        # Initialize PaddleOCR (try 3.x minimal params first, then 2.x)
        ocr = None
        for init_kwargs in [
            {'lang': lang},                           # PaddleOCR 3.x
            {'use_angle_cls': True, 'lang': lang},    # PaddleOCR 2.x
        ]:
            try:
                ocr = PaddleOCR(**init_kwargs)
                break
            except (ValueError, TypeError):
                continue

        if ocr is None:
            print("  [ERROR] Failed to initialize PaddleOCR")
            return None

        # Run OCR
        try:
            result = ocr.ocr(actual_path)
        except TypeError:
            try:
                result = ocr.ocr(actual_path, cls=True)
            except Exception:
                return None

        # Extract texts - try PaddleOCR 3.x format first
        texts = _extract_texts_v3(result)
        if texts:
            return texts

        # Fallback to 2.x format
        texts = _extract_texts_v2(result)
        if texts:
            return texts

        return None

    except Exception as e:
        print(f"  [ERROR] PaddleOCR failed: {e}")
        return None
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
                os.rmdir(os.path.dirname(temp_path))
            except OSError:
                pass


def _run_paddleocr_subprocess(python_cmd: str, img_path: str,
                               lang: str) -> Optional[List[str]]:
    """Run PaddleOCR via subprocess using a different Python interpreter.

    This is needed when PaddleOCR is installed in a different Python
    environment (e.g., system Python) than the one running this script.
    """
    import subprocess

    # Handle path encoding: copy to ASCII-safe temp path
    temp_path = None
    actual_path = img_path
    try:
        img_path.encode('ascii')
    except UnicodeEncodeError:
        temp_dir = tempfile.mkdtemp(prefix='ocr_merge_')
        ext = os.path.splitext(img_path)[1]
        temp_path = os.path.join(temp_dir, f'temp_img{ext}')
        shutil.copy2(img_path, temp_path)
        actual_path = temp_path

    try:
        # Write a helper script that runs PaddleOCR and outputs JSON
        helper_script = '''
import json
import sys
import os

img_path = sys.argv[1]
lang = sys.argv[2] if len(sys.argv) > 2 else "ch"

# Copy to temp if path has non-ASCII
import tempfile
import shutil
temp_path = None
actual_path = img_path
try:
    img_path.encode("ascii")
except UnicodeEncodeError:
    temp_dir = tempfile.mkdtemp(prefix="ocr_sub_")
    ext = os.path.splitext(img_path)[1]
    temp_path = os.path.join(temp_dir, "temp_img" + ext)
    shutil.copy2(img_path, temp_path)
    actual_path = temp_path

try:
    from paddleocr import PaddleOCR
    ocr = None
    for kwargs in [{"lang": lang}, {"use_angle_cls": True, "lang": lang}]:
        try:
            ocr = PaddleOCR(**kwargs)
            break
        except (ValueError, TypeError):
            continue

    if ocr is None:
        print(json.dumps({"error": "Failed to init PaddleOCR"}))
        sys.exit(1)

    try:
        result = ocr.ocr(actual_path)
    except TypeError:
        try:
            result = ocr.ocr(actual_path, cls=True)
        except Exception as e:
            print(json.dumps({"error": str(e)}))
            sys.exit(1)

    texts = []
    for res in result:
        if hasattr(res, "json") and isinstance(res.json, dict):
            rec_texts = res.json.get("res", {}).get("rec_texts", [])
            texts.extend(rec_texts)
        elif hasattr(res, "rec_texts"):
            texts.extend(res.rec_texts)
        elif isinstance(res, dict) and "res" in res:
            rec_texts = res["res"].get("rec_texts", [])
            texts.extend(rec_texts)
        elif isinstance(res, list):
            for page in res:
                if page is None:
                    continue
                for line in page:
                    if isinstance(line, (list, tuple)) and len(line) >= 2:
                        ti = line[1]
                        if isinstance(ti, (list, tuple)) and len(ti) >= 1:
                            texts.append(str(ti[0]))
                        elif isinstance(ti, str):
                            texts.append(ti)

    print(json.dumps({"texts": texts}, ensure_ascii=False))
finally:
    if temp_path and os.path.exists(temp_path):
        try:
            os.remove(temp_path)
            os.rmdir(os.path.dirname(temp_path))
        except OSError:
            pass
'''
        script_path = os.path.join(tempfile.mkdtemp(prefix='ocr_helper_'), 'paddleocr_helper.py')
        with open(script_path, 'w', encoding='utf-8') as f:
            f.write(helper_script)

        try:
            proc = subprocess.run(
                [python_cmd, script_path, actual_path, lang],
                capture_output=True, timeout=600,
                encoding='utf-8', errors='replace',
            )

            if proc.returncode != 0:
                print(f"  [ERROR] PaddleOCR subprocess failed: {proc.stderr[:200]}")
                return None

            # Parse JSON output - handle PaddleOCR download messages on stderr
            stdout = proc.stdout.strip()
            # Find the JSON line (last line that starts with {)
            for line in reversed(stdout.split('\n')):
                line = line.strip()
                if line.startswith('{'):
                    stdout = line
                    break

            data = json.loads(stdout)
            if 'error' in data:
                print(f"  [ERROR] PaddleOCR error: {data['error']}")
                return None

            return data.get('texts', [])

        except subprocess.TimeoutExpired:
            print("  [ERROR] PaddleOCR subprocess timed out")
            return None
        except json.JSONDecodeError as e:
            print(f"  [ERROR] Failed to parse PaddleOCR output: {e}")
            return None
        finally:
            try:
                os.remove(script_path)
                os.rmdir(os.path.dirname(script_path))
            except OSError:
                pass

    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
                os.rmdir(os.path.dirname(temp_path))
            except OSError:
                pass


def _extract_texts_v3(result) -> Optional[List[str]]:
    """Extract texts from PaddleOCR 3.x OCRResult objects.

    PaddleOCR 3.x returns OCRResult objects where:
      - res.json is a dict with key 'res' -> {'rec_texts': [...]}
      - Or res has attribute rec_texts
    """
    texts = []
    try:
        for res in result:
            if hasattr(res, 'json') and isinstance(res.json, dict):
                rec_texts = res.json.get('res', {}).get('rec_texts', [])
                texts.extend(rec_texts)
            elif hasattr(res, 'rec_texts'):
                texts.extend(res.rec_texts)
            elif isinstance(res, dict) and 'res' in res:
                rec_texts = res['res'].get('rec_texts', [])
                texts.extend(rec_texts)
    except (AttributeError, KeyError, TypeError, IndexError):
        return None
    return texts if texts else None


def _extract_texts_v2(result) -> Optional[List[str]]:
    """Extract texts from PaddleOCR 2.x nested list format."""
    texts = []
    try:
        for page in result:
            if page is None:
                continue
            for line in page:
                if isinstance(line, (list, tuple)) and len(line) >= 2:
                    text_info = line[1]
                    if isinstance(text_info, (list, tuple)) and len(text_info) >= 1:
                        texts.append(str(text_info[0]))
                    elif isinstance(text_info, str):
                        texts.append(text_info)
    except (TypeError, IndexError):
        return None
    return texts if texts else None


def crop_pdf_region(pdf_path: str, page_idx: int, bbox: List[float],
                    output_path: str) -> bool:
    """Crop a region from a PDF page and save as image for OCR."""
    try:
        import pypdfium2 as pdfium
        from PIL import Image
    except ImportError:
        print("  [ERROR] pypdfium2 or PIL/Pillow not installed, cannot crop PDF")
        return False

    try:
        pdf = pdfium.PdfDocument(pdf_path)
        if page_idx >= len(pdf):
            print(f"  [ERROR] Page index {page_idx} out of range (PDF has {len(pdf)} pages)")
            pdf.close()
            return False

        page = pdf[page_idx]

        # Render page at 2x resolution for better OCR quality
        scale = 2
        bitmap = page.render(scale=scale)
        pil_image = bitmap.to_pil()

        page_width = page.get_width()
        page_height = page.get_height()
        img_width, img_height = pil_image.size

        # Convert PDF coordinates to image coordinates
        # PDF: origin at bottom-left, in points (1/72 inch)
        # Image: origin at top-left, in pixels
        x0, y0, x1, y1 = bbox

        left = int(x0 * scale)
        top = int((page_height - y1) * scale)
        right = int(x1 * scale)
        bottom = int((page_height - y0) * scale)

        # Add small padding for better OCR context
        padding = 5
        left = max(0, left - padding)
        top = max(0, top - padding)
        right = min(img_width, right + padding)
        bottom = min(img_height, bottom + padding)

        cropped = pil_image.crop((left, top, right, bottom))
        cropped.save(output_path)

        pdf.close()
        return True

    except Exception as e:
        print(f"  [ERROR] Failed to crop PDF: {e}")
        return False


def fix_garbled_text(content: str, garbled_regions: List[Dict],
                     pdf_path: Optional[str] = None) -> Tuple[str, int]:
    """Find and replace garbled text in the markdown content.

    For each garbled region:
    1. Crop the PDF page region to an image
    2. Run PaddleOCR on the cropped image
    3. Replace the garbled text in content with OCR result
    """
    if not garbled_regions:
        return content, 0

    if not pdf_path or not os.path.exists(pdf_path):
        print("  [WARN] No PDF file available for garbled text fix, skipping")
        return content, 0

    count = 0
    temp_dir = tempfile.mkdtemp(prefix='ocr_merge_crop_')

    try:
        for region in garbled_regions:
            page_idx = region['page_idx']
            bbox = region['bbox']

            if not bbox or len(bbox) < 4:
                continue

            # Crop PDF region
            crop_path = os.path.join(temp_dir, f'crop_p{page_idx}_{bbox[0]:.0f}_{bbox[1]:.0f}.png')
            if not crop_pdf_region(pdf_path, page_idx, bbox, crop_path):
                continue

            # OCR the cropped region
            ocr_texts = run_paddleocr(crop_path)
            if not ocr_texts:
                print(f"  [WARN] OCR returned no text for page {page_idx+1} region")
                continue

            ocr_text = ''.join(ocr_texts)

            # Replace garbled text in content
            lines = content.split('\n')
            new_lines = []

            for line in lines:
                if has_garbled_text(line):
                    # Try to preserve section headers like "3.流动性风险："
                    header_match = re.match(r'^(\d+\.[^：]+：)', line)
                    if header_match:
                        header = header_match.group(1)
                        new_lines.append(header + ocr_text)
                        count += 1
                        print(f"  [FIX] Replaced garbled text after '{header}'")
                    else:
                        # Check if line is mostly garbled
                        garbled_ratio = sum(1 for ch in line if is_garbled_char(ch)) / max(len(line), 1)
                        if garbled_ratio > 0.1:
                            new_lines.append(ocr_text)
                            count += 1
                            print(f"  [FIX] Replaced entirely garbled line")
                        else:
                            # Partially garbled - skip for now, may need manual review
                            new_lines.append(line)
                            print(f"  [WARN] Partially garbled line (manual review needed): {line[:50]}...")
                else:
                    new_lines.append(line)

            content = '\n'.join(new_lines)

    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)

    return content, count


# ============================================================
# Main
# ============================================================

def main():
    parser = argparse.ArgumentParser(
        description='Merge MinerU OCR results with secondary PaddleOCR results',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
    python merge_ocr.py /path/to/mineru_output
    python merge_ocr.py /path/to/mineru_output --output merged.md
    python merge_ocr.py /path/to/mineru_output --skip-garbled-fix
        """)
    parser.add_argument('input_dir', help='MinerU output directory path')
    parser.add_argument('--output', '-o', help='Output file path (default: <input_dir>/full_merged.md)')
    parser.add_argument('--skip-garbled-fix', action='store_true',
                        help='Skip garbled text detection and fix')
    args = parser.parse_args()

    work_dir = os.path.abspath(args.input_dir)
    output_path = args.output or os.path.join(work_dir, 'full_merged.md')

    print("=" * 60)
    print("MinerU OCR Merge Tool")
    print("=" * 60)
    print(f"Input:  {work_dir}")
    print(f"Output: {output_path}")
    print()

    # Find required files
    print("[1/6] Finding required files...")
    try:
        files = find_files(work_dir)
    except FileNotFoundError as e:
        print(f"  [ERROR] {e}")
        sys.exit(1)

    print(f"  full.md:           OK")
    print(f"  images/:           OK")
    print(f"  2-OCR/:            OK")
    print(f"  content_list.json: {'OK' if 'content_list_json' in files else 'NOT FOUND (optional)'}")
    print(f"  origin PDF:        {'OK' if 'origin_pdf' in files else 'NOT FOUND (optional)'}")
    print()

    # Step 1: Read and clean full.md
    print("[2/6] Reading and cleaning full.md...")
    content = read_and_clean(files['full_md'])
    print(f"  Content: {len(content)} chars, {content.count(chr(10))+1} lines")
    print()

    # Step 2: Replace image references
    print("[3/6] Replacing image references...")
    content, img_count, referenced_images = replace_image_references(content, files['ocr_dir'])
    print(f"  Replaced: {img_count} image references")
    print(f"  Referenced images: {len(referenced_images)}")
    print()

    # Step 3: Parse content_list_v2.json for equation mappings
    print("[4/6] Building equation mappings...")
    items = parse_content_list_json(files.get('content_list_json', ''))
    json_mappings = find_equation_mappings(items, files['ocr_dir'])
    print(f"  Equation mappings from JSON: {len(json_mappings)}")

    # Fallback: find unreferenced images
    fallback_mappings = find_unreferenced_image_mappings(
        files['images_dir'], files['ocr_dir'], referenced_images
    )
    print(f"  Fallback mappings (unreferenced images): {len(fallback_mappings)}")
    print()

    # Step 4: Replace LaTeX blocks
    print("[5/6] Replacing LaTeX formula blocks...")
    content, eq_count = replace_latex_blocks(content, json_mappings, fallback_mappings)
    print(f"  Replaced: {eq_count} LaTeX blocks")
    print()

    # Step 5: Fix garbled text
    garbled_count = 0
    if not args.skip_garbled_fix:
        print("[6/6] Detecting and fixing garbled text...")
        garbled_regions = find_garbled_regions(items)
        if garbled_regions:
            content, garbled_count = fix_garbled_text(
                content, garbled_regions,
                files.get('origin_pdf'),
            )
        else:
            # Also scan content directly for garbled characters
            garbled_line_count = sum(1 for line in content.split('\n') if has_garbled_text(line))
            if garbled_line_count > 0:
                print(f"  [WARN] Found {garbled_line_count} lines with potential garbled text (not in JSON)")
                print("  [WARN] These may need manual review")
                for idx, line in enumerate(content.split('\n')):
                    if has_garbled_text(line):
                        print(f"    Line {idx+1}: {line[:80]}...")
            else:
                print("  No garbled text detected")
        print(f"  Fixed: {garbled_count} garbled text regions")
    else:
        print("[6/6] Garbled text fix skipped (--skip-garbled-fix)")
    print()

    # Step 6: Write output
    print(f"Writing output to {output_path}...")
    with open(output_path, 'w', encoding='utf-8') as f:
        f.write(content)

    print()
    print("=" * 60)
    print("Done! Summary:")
    print(f"  Image references replaced: {img_count}")
    print(f"  LaTeX blocks replaced:     {eq_count}")
    print(f"  Garbled text fixed:        {garbled_count}")
    print(f"  Output: {output_path}")
    print("=" * 60)


if __name__ == '__main__':
    main()
