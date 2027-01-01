"""Headless browser acceptance for delivered frontend pages.

Drives the system Chrome/Edge in headless mode through the DevTools protocol
(``scripts/browser_probe.mjs``, Node >= 22, no npm dependencies). Static checks
cannot see layout overflow, contrast or real interaction; this module runs the
bundled page in a real browser and turns what it observes into host-owned
verification failures:

* console errors / uncaught page exceptions / external network requests
* horizontal overflow, touch-target size and colour contrast at 375/768/1440
* structural accessibility (labels, names, landmarks, heading order, lang)
* keyboard focus order and visible focus indicator
* capability interaction probes (carousel, search filter, selection grid, ...)
* declarative E2E scenarios with per-case mocked ``/api/action`` responses
* screenshots with optional visual regression baselines (pure-Python PNG diff)

When Node or a browser is unavailable the probe is *skipped* (reported, never
silently treated as passed); static gates still apply.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import zlib

VIEWPORTS = ("375x812", "768x1024", "1440x900")
MIN_TOUCH_TARGET = 24
BUDGET_DOM_NODES = 2500
BUDGET_DCL_MS = 2500
BUDGET_LOAD_MS = 4000
VISUAL_DIFF_THRESHOLD = 0.005
PROBE_TIMEOUT_SECONDS = 90

_REPO_ROOT = Path(__file__).resolve().parents[2]
_PROBE = _REPO_ROOT / "scripts" / "browser_probe.mjs"


def probe_script():
    return _PROBE if _PROBE.is_file() else None


def find_node():
    return shutil.which("node")


def unavailable_reason():
    if os.getenv("FLOWSTUDIO_DISABLE_BROWSER_VERIFY", "").strip().casefold() in {"1", "true", "yes"}:
        return "disabled"
    if not find_node():
        return "node_unavailable"
    if probe_script() is None:
        return "probe_script_missing"
    return None


def run_probe(html, *, capabilities=(), viewports=VIEWPORTS, e2e_specs=None, default_mocks=None,
              screenshots_dir=None, timeout=PROBE_TIMEOUT_SECONDS):
    """在临时目录运行一次无头浏览器探针，返回原始 JSON 报告（或 skipped/error）。"""
    reason = unavailable_reason()
    if reason:
        return {"status": "skipped", "reason": reason}
    node = find_node()
    with tempfile.TemporaryDirectory(prefix="fs-browser-verify-") as directory:
        root = Path(directory)
        report_path = root / "report.json"
        plan = {
            "html": html, "capabilities": list(capabilities or ()), "viewports": list(viewports or VIEWPORTS),
            "screenshotsDir": str(Path(screenshots_dir).resolve()) if screenshots_dir else None,
            "defaultMocks": default_mocks or {}, "e2e": e2e_specs or [],
        }
        (root / "plan.json").write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
        env = {**os.environ}
        try:
            completed = subprocess.run(
                [node, str(probe_script()), "--plan", str(root / "plan.json"), "--out", str(report_path)],
                capture_output=True, timeout=timeout, env=env)
        except subprocess.TimeoutExpired:
            return {"status": "error", "error": "browser_probe_timeout"}
        except OSError as error:
            return {"status": "error", "error": f"browser_probe_failed: {error}"}
        if not report_path.is_file():
            tail = (completed.stderr or completed.stdout or b"").decode("utf-8", errors="replace")[-600:]
            return {"status": "error", "error": "browser_probe_no_report: " + tail.strip()}
        try:
            return json.loads(report_path.read_text(encoding="utf-8"))
        except (ValueError, OSError) as error:
            return {"status": "error", "error": f"browser_probe_bad_report: {error}"}


def _clip(value, limit=180):
    text = str(value or "")
    return text if len(text) <= limit else text[:limit] + "..."


def evaluate_report(report, *, touch_min=MIN_TOUCH_TARGET, performance=True):
    """把探针报告转成宿主可读的失败条目；空列表代表真实浏览器验收通过。"""
    failures = []
    if not isinstance(report, dict) or report.get("status") == "skipped":
        return failures
    if report.get("status") == "error":
        return [{"code": "BROWSER_VERIFY_ERROR", "category": "browser",
                 "message": "无头浏览器验收执行失败：" + _clip(report.get("error"))}]

    def add(code, category, message, **extra):
        failures.append({"code": code, "category": category, "message": message, **extra})

    console = report.get("consoleErrors") or []
    if console:
        sample = "；".join(_clip(item.get("text"), 100) for item in console[:3])
        add("BROWSER_CONSOLE_ERROR", "console", f"浏览器控制台出现 {len(console)} 条错误：{sample}")
    page_errors = report.get("pageErrors") or []
    if page_errors:
        sample = "；".join(_clip(item.get("text"), 100) for item in page_errors[:3])
        add("BROWSER_PAGE_ERROR", "console", f"页面抛出未捕获异常：{sample}")
    violations = report.get("networkViolations") or []
    if violations:
        sample = "；".join(_clip(item.get("url"), 120) for item in violations[:3])
        add("BROWSER_NETWORK_VIOLATION", "network", f"页面发起了外部网络请求（只允许同源 /api/action）：{sample}")
    failed = report.get("failedRequests") or []
    if failed:
        sample = "；".join(_clip(f"{item.get('url')} ({item.get('status') or item.get('error')})", 120) for item in failed[:3])
        add("BROWSER_REQUEST_FAILED", "network", f"页面请求失败：{sample}")

    audits = report.get("audits") or {}
    for viewport, audit in sorted(audits.items()):
        layout = audit.get("layout") or {}
        if layout.get("overflow"):
            offenders = "，".join(layout.get("offenders") or [])
            add("BROWSER_LAYOUT_OVERFLOW", "responsive",
                f"{viewport} 视口出现横向溢出（scrollWidth={layout.get('scrollWidth')} > "
                f"innerWidth={layout.get('innerWidth')}）：{_clip(offenders, 160)}")
        touch = audit.get("touch") or []
        if touch:
            sample = "；".join(f"{item.get('selector')} {item.get('width')}x{item.get('height')}" for item in touch[:4])
            add("BROWSER_TOUCH_TARGET", "responsive",
                f"{viewport} 有 {len(touch)} 个交互控件小于 {touch_min}px 触控尺寸：{sample}")
        contrast = audit.get("contrast") or []
        if contrast:
            sample = "；".join(f"{item.get('selector')} 对比度 {item.get('ratio')} < {item.get('required')}"
                              for item in contrast[:4])
            add("BROWSER_COLOR_CONTRAST", "accessibility",
                f"{viewport} 有 {len(contrast)} 处文本颜色对比度不足：{sample}")
        issues = audit.get("a11y") or []
        if issues:
            sample = "；".join(f"{item.get('rule')}: {_clip(item.get('detail'), 90)}" for item in issues[:4])
            add("BROWSER_A11Y", "accessibility", f"{viewport} 可访问性检查未通过：{sample}")
        for probe in audit.get("interactions") or []:
            if probe.get("status") == "failed":
                add("BROWSER_INTERACTION_FAILED", "interaction",
                    f"能力交互验收失败 [{probe.get('capability')}]：{_clip(probe.get('detail'))}",
                    capability=probe.get("capability"))
        info = audit.get("performance") or {}
        if performance and viewport == next(iter(audits)):
            if (info.get("domContentLoadedMs") or 0) > BUDGET_DCL_MS:
                add("BROWSER_PERFORMANCE_BUDGET", "performance",
                    f"DOMContentLoaded {info.get('domContentLoadedMs')}ms 超过预算 {BUDGET_DCL_MS}ms")
            if (info.get("loadMs") or 0) > BUDGET_LOAD_MS:
                add("BROWSER_PERFORMANCE_BUDGET", "performance",
                    f"load {info.get('loadMs')}ms 超过预算 {BUDGET_LOAD_MS}ms")
            if (info.get("domNodes") or 0) > BUDGET_DOM_NODES:
                add("BROWSER_PERFORMANCE_BUDGET", "performance",
                    f"DOM 节点数 {info.get('domNodes')} 超过预算 {BUDGET_DOM_NODES}")

    keyboard = report.get("keyboard")
    if isinstance(keyboard, dict):
        if not keyboard.get("stops"):
            add("BROWSER_KEYBOARD_FOCUS", "accessibility", "按 Tab 键无法聚焦到任何交互元素")
        elif keyboard.get("withoutIndicator"):
            sample = "，".join(keyboard["withoutIndicator"][:4])
            add("BROWSER_KEYBOARD_FOCUS", "accessibility",
                f"以下控件获得键盘焦点时没有可见焦点指示：{sample}")

    for item in report.get("e2e") or []:
        if item.get("status") == "FAIL":
            failures.append({"code": "E2E_STEP_FAILED", "category": "e2e", "spec": item.get("spec"),
                             "case_id": item.get("case_id"),
                             "message": _clip(item.get("failure") or "E2E 用例失败", 400)})
    return failures


def scenario_files(report):
    """从探针报告提取 E2E 结果（供上层生成逐用例检查项）。"""
    return list(report.get("e2e") or []) if isinstance(report, dict) else []


# --------------------------------------------------------------------------- PNG diff

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def decode_png(data):
    """解析 8 位 RGB/RGBA 非隔行 PNG，返回 ``(width, height, channels, pixels)``。"""
    if not data.startswith(_PNG_SIGNATURE):
        raise ValueError("not a png")
    offset, header, idat = 8, None, bytearray()
    while offset + 8 <= len(data):
        length, kind = struct.unpack(">I4s", data[offset:offset + 8])
        payload = data[offset + 8:offset + 8 + length]
        offset += 12 + length
        if kind == b"IHDR":
            header = struct.unpack(">IIBBBBB", payload)
        elif kind == b"IDAT":
            idat.extend(payload)
        elif kind == b"IEND":
            break
    if header is None:
        raise ValueError("missing IHDR")
    width, height, depth, color, _, _, interlace = header
    if depth != 8 or interlace != 0 or color not in (2, 6):
        raise ValueError("unsupported png format")
    channels = 3 if color == 2 else 4
    raw = zlib.decompress(bytes(idat))
    stride = width * channels
    pixels = bytearray(height * stride)
    previous = bytearray(stride)
    position = 0
    for row in range(height):
        filter_type = raw[position]
        position += 1
        line = bytearray(raw[position:position + stride])
        position += stride
        if filter_type == 1:
            for i in range(channels, stride):
                line[i] = (line[i] + line[i - channels]) & 0xFF
        elif filter_type == 2:
            for i in range(stride):
                line[i] = (line[i] + previous[i]) & 0xFF
        elif filter_type == 3:
            for i in range(stride):
                left = line[i - channels] if i >= channels else 0
                line[i] = (line[i] + ((left + previous[i]) >> 1)) & 0xFF
        elif filter_type == 4:
            for i in range(stride):
                left = line[i - channels] if i >= channels else 0
                up = previous[i]
                up_left = previous[i - channels] if i >= channels else 0
                estimate = left + up - up_left
                pa, pb, pc = abs(estimate - left), abs(estimate - up), abs(estimate - up_left)
                predictor = left if pa <= pb and pa <= pc else (up if pb <= pc else up_left)
                line[i] = (line[i] + predictor) & 0xFF
        elif filter_type != 0:
            raise ValueError("unsupported png filter")
        pixels[row * stride:(row + 1) * stride] = line
        previous = line
    return width, height, channels, bytes(pixels)


def png_diff_ratio(first_path, second_path, *, tolerance=16):
    """两张 PNG 的差异像素占比；尺寸不同直接视为完全不同。"""
    try:
        width_a, height_a, channels_a, pixels_a = decode_png(Path(first_path).read_bytes())
        width_b, height_b, channels_b, pixels_b = decode_png(Path(second_path).read_bytes())
    except (OSError, ValueError, zlib.error):
        return 1.0
    if (width_a, height_a) != (width_b, height_b):
        return 1.0
    channels = min(channels_a, channels_b)
    total = width_a * height_a
    if total == 0:
        return 0.0
    differing = 0
    step_a, step_b = channels_a, channels_b
    for index in range(total):
        base_a, base_b = index * step_a, index * step_b
        if (abs(pixels_a[base_a] - pixels_b[base_b]) > tolerance
                or abs(pixels_a[base_a + 1] - pixels_b[base_b + 1]) > tolerance
                or abs(pixels_a[base_a + 2] - pixels_b[base_b + 2]) > tolerance):
            differing += 1
    return differing / total


def compare_baselines(screenshots, baseline_dir, *, threshold=VISUAL_DIFF_THRESHOLD):
    """把本次截图与基线比较；基线缺失时首次落盘作为基线。返回失败条目列表。"""
    failures = []
    if not baseline_dir or not screenshots:
        return failures
    root = Path(baseline_dir)
    root.mkdir(parents=True, exist_ok=True)
    for viewport, shot in sorted(screenshots.items()):
        path = shot.get("path") if isinstance(shot, dict) else None
        if not path or not Path(path).is_file():
            continue
        baseline = root / f"{viewport.replace('x', '_')}.png"
        if not baseline.is_file():
            shutil.copyfile(path, baseline)
            continue
        if shot.get("sha256") and baseline.read_bytes() == Path(path).read_bytes():
            continue
        ratio = png_diff_ratio(baseline, path)
        if ratio > threshold:
            failures.append({"code": "VISUAL_REGRESSION", "category": "visual",
                             "message": f"{viewport} 视口截图与视觉基线差异 {ratio:.1%}，超过阈值 {threshold:.0%}",
                             "viewport": viewport, "ratio": round(ratio, 4)})
    return failures


def verify_html(html, *, capabilities=(), viewports=VIEWPORTS, e2e_specs=None, default_mocks=None,
                screenshots_dir=None, baseline_dir=None, timeout=PROBE_TIMEOUT_SECONDS):
    """完整浏览器验收：加载、审计、交互、E2E、截图基线；返回结构化结果。"""
    temporary = None
    target_shots = Path(screenshots_dir).resolve() if screenshots_dir else None
    if baseline_dir and target_shots is None:
        temporary = tempfile.TemporaryDirectory(prefix="fs-shots-")
        target_shots = Path(temporary.name)
    try:
        report = run_probe(html, capabilities=capabilities, viewports=viewports, e2e_specs=e2e_specs,
                           default_mocks=default_mocks, screenshots_dir=target_shots, timeout=timeout)
        if isinstance(report, dict) and report.get("status") == "skipped":
            return {"status": "skipped", "reason": report.get("reason"), "failures": [], "report": report}
        failures = evaluate_report(report)
        if isinstance(report, dict) and report.get("status") == "completed":
            failures.extend(compare_baselines(report.get("screenshots") or {}, baseline_dir))
        status = "passed" if not failures else "failed"
        return {"status": status, "failures": failures, "report": report}
    finally:
        if temporary is not None:
            temporary.cleanup()


def verify_project(files, *, contract=None, capabilities=(), e2e_documents=None,
                   baseline_dir=None, screenshots_dir=None, timeout=PROBE_TIMEOUT_SECONDS):
    """组装目录级前端验收：打包多文件工程 → 真实浏览器审计 → 运行 E2E 场景。

    ``files`` 是 ``{target_path: text}``（``frontend.html`` 及可选 ``frontend/**``
    伴随文件），``e2e_documents`` 是 ``{path: json_text}``。返回
    ``{"status", "failures", "report", "bundle"?}``；浏览器不可用时 status=skipped。
    """
    from . import frontend_e2e
    from . import frontend_project

    if not isinstance(files, dict) or frontend_project.FRONTEND_ENTRY not in files:
        return {"status": "failed", "report": None,
                "failures": [{"code": "FRONTEND_ENTRY_MISSING", "category": "bundle",
                              "message": "缺少 frontend.html 入口页"}]}
    bundle = frontend_project.bundle_from_files(files, contract=contract, capabilities=capabilities)
    if bundle is None or bundle.get("issues"):
        issues = bundle.get("issues") if isinstance(bundle, dict) else []
        return {"status": "failed", "report": None, "bundle": bundle,
                "failures": [{"code": item.get("code", "FRONTEND_BUNDLE_INVALID"), "category": "bundle",
                              "message": _clip(item.get("message") or "前端工程打包失败")} for item in issues[:6]]}
    specs, failures = [], []
    for name, content in sorted((e2e_documents or {}).items()):
        issue = frontend_e2e.inspect_e2e(content)
        if issue:
            document = None
        else:
            try:
                document = json.loads(content) if isinstance(content, str) else content
            except (ValueError, TypeError):
                issue = {"code": "FRONTEND_E2E_SCHEMA", "message": f"{name} 不是合法的 JSON 场景文件"}
                document = None
        if issue:
            failures.append({"code": issue["code"], "category": "e2e", "spec": name,
                             "message": issue.get("message", "")})
            continue
        specs.append({"spec": name, "cases": document.get("cases") or []})
    if failures:
        return {"status": "failed", "failures": failures, "report": None, "bundle": bundle}
    outcome = verify_html(bundle["html"], capabilities=list(capabilities or ()), e2e_specs=specs,
                          baseline_dir=baseline_dir, screenshots_dir=screenshots_dir, timeout=timeout)
    result = {"status": outcome["status"], "failures": outcome.get("failures", []),
              "report": outcome.get("report"), "bundle": bundle}
    if outcome.get("reason"):
        result["reason"] = outcome["reason"]
    return result


if __name__ == "__main__":  # pragma: no cover - 手动审计入口
    import argparse

    parser = argparse.ArgumentParser(description="Run the FlowStudio headless browser audit on an HTML file.")
    parser.add_argument("html")
    parser.add_argument("--capabilities", default="")
    parser.add_argument("--baseline", default=None)
    parser.add_argument("--screenshots", default=None)
    arguments = parser.parse_args()
    page = Path(arguments.html).read_text(encoding="utf-8")
    outcome = verify_html(page, capabilities=[item for item in arguments.capabilities.split(",") if item],
                          screenshots_dir=arguments.screenshots, baseline_dir=arguments.baseline)
    print(json.dumps({"status": outcome["status"], "failures": outcome["failures"]}, ensure_ascii=False, indent=2))
