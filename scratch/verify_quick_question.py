import json
import re
import time
from pathlib import Path
from playwright.sync_api import sync_playwright

FRONTEND_URL = "http://127.0.0.1:3010"
ARTIFACT_DIR = Path(r"C:\Users\Lakshya Singh\.gemini\antigravity\brain\0418316d-0f76-4571-8f68-c86fcf763b11")

UUID_RE = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
HEX_RE = re.compile(r"\b[0-9a-fA-F]{24,}\b")
PATH_RE = re.compile(r"[A-Za-z]:\\[^\s]+|/(?:Users|home|srv|app|tmp|var)/[^\s]+")
INTERNAL_RE = re.compile(r"\b(?:question_id|sha256|sha-256)\b", re.IGNORECASE)


def assert_clean_text(text: str, label: str) -> None:
    assert not UUID_RE.search(text), f"{label} leaked UUID: {text}"
    assert not HEX_RE.search(text), f"{label} leaked long hex hash: {text}"
    assert not PATH_RE.search(text), f"{label} leaked file path: {text}"
    assert not INTERNAL_RE.search(text), f"{label} leaked internal label: {text}"


def main() -> None:
    console_errors: list[str] = []
    stream_done_payloads: list[dict] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()

        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        page.on("pageerror", lambda err: console_errors.append(str(err)))

        def _on_response(resp):
            if resp.url.endswith("/ask/stream") and resp.status == 200:
                try:
                    raw = resp.text()
                    for line in raw.splitlines():
                        if line.startswith("data:"):
                            obj = json.loads(line[5:].strip())
                            if "timings_ms" in obj:
                                stream_done_payloads.append(obj)
                except Exception:
                    pass

        page.on("response", _on_response)

        page.goto(FRONTEND_URL, wait_until="networkidle")

        # Sign in as existing Admin user
        page.get_by_role("button", name="Sign in").first.click()
        dialog = page.get_by_role("dialog")
        dialog.locator('input[name="sahayak-signin-username"]').fill("verify_adm_d1566a@sahayak.edu")
        dialog.locator('input[name="sahayak-password-field"]').fill("StrongTestPass!1")
        dialog.locator('button[type="submit"]').click()

        page.wait_for_selector("button:has-text('Sign out')", timeout=15000)

        # Open Quick Question modal via AI button
        page.locator('button[aria-label="Open Quick Question AI"]').click()
        qq_dialog = page.locator('[role="dialog"][aria-labelledby="qq-title"]')
        qq_dialog.wait_for(state="visible", timeout=5000)

        # Check NO PDF button exists in chat
        pdf_buttons = qq_dialog.locator("button").filter(has_text=re.compile(r"pdf", re.IGNORECASE))
        assert pdf_buttons.count() == 0, f"Found unexpected PDF button(s): {pdf_buttons.count()}"

        # Question 1: Ordinary English question + timing measurement
        q1_input = qq_dialog.locator('input[placeholder*="Ask a question"]')
        q1_input.fill("Explain Newton's second law of motion and momentum in simple points.")
        t_start = time.perf_counter()
        qq_dialog.locator('button[type="submit"]').click()

        qq_dialog.locator(".quick-assistant-card .quick-answer-body").first.wait_for(state="visible", timeout=10000)
        first_words_ms = round((time.perf_counter() - t_start) * 1000, 1)

        # Wait until input is re-enabled (stream done + history synced)
        qq_dialog.locator('input[placeholder*="Ask a question"]:not([disabled])').wait_for(state="attached", timeout=15000)
        full_answer_ms = round((time.perf_counter() - t_start) * 1000, 1)

        ans1_text = qq_dialog.locator(".quick-assistant-card .quick-answer-body").first.inner_text()
        assert len(ans1_text.strip()) > 20, "Answer 1 unexpectedly empty"
        assert_clean_text(ans1_text, "Answer 1")

        # Copy answer button must exist
        copy_btn = qq_dialog.locator("button.quick-copy-btn").first
        assert copy_btn.is_visible(), "Copy answer button missing"

        # Question 2: Table question
        q1_input.fill("Give a Markdown table comparing Newton's first law, second law, and third law with formulas and examples.")
        t2_start = time.perf_counter()
        qq_dialog.locator('button[type="submit"]').click()
        qq_dialog.locator('input[placeholder*="Ask a question"]:not([disabled])').wait_for(state="attached", timeout=15000)
        q2_full_ms = round((time.perf_counter() - t2_start) * 1000, 1)
        table_count = qq_dialog.locator(".quick-assistant-card .quick-md-table").count()
        assert table_count >= 1, (
            "Expected Markdown table to render in DOM; got answers: "
            + repr(qq_dialog.locator(".quick-assistant-card .quick-answer-body").all_inner_texts())
        )

        all_answers = qq_dialog.locator(".quick-assistant-card .quick-answer-body").all_inner_texts()
        for idx, txt in enumerate(all_answers):
            assert_clean_text(txt, f"Rendered answer #{idx + 1}")
        all_citations = qq_dialog.locator(".quick-citations").all_inner_texts()
        for idx, txt in enumerate(all_citations):
            assert_clean_text(txt, f"Citation #{idx + 1}")

        # Verify zero PDF buttons still
        assert qq_dialog.locator("button").filter(has_text=re.compile(r"pdf", re.IGNORECASE)).count() == 0

        # Screenshot at 1440px
        page.screenshot(path=str(ARTIFACT_DIR / "qq_1440.png"))

        # Resize to 375px mobile & verify no horizontal overflow and table fits cleanly
        page.set_viewport_size({"width": 375, "height": 812})
        page.wait_for_timeout(300)
        overflow_375 = page.evaluate(
            "document.documentElement.scrollWidth > document.documentElement.clientWidth"
        )
        assert not overflow_375, "Horizontal scroll detected on 375px mobile"
        page.screenshot(path=str(ARTIFACT_DIR / "qq_375.png"))

        browser.close()

    assert len(console_errors) == 0, f"Console errors observed: {console_errors}"

    report = {
        "q1_first_words_ms": first_words_ms,
        "q1_full_answer_ms": full_answer_ms,
        "q2_table_full_ms": q2_full_ms,
        "table_rendered": True,
        "pdf_button_count": 0,
        "console_errors": len(console_errors),
        "stage_timings": [p.get("timings_ms") for p in stream_done_payloads],
        "answer_preview_len": [len(p.get("answer", "")) for p in stream_done_payloads],
    }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
