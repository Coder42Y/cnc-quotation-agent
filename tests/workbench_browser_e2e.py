"""Exercise the shipped workbench with Chromium, real uploads and actual downloads."""
import argparse
import json
from decimal import Decimal
from pathlib import Path

from playwright.sync_api import expect, sync_playwright
from pypdf import PdfReader, PdfWriter


def run(page, url, samples, out):
    failures, page_errors = [], []
    page.on("pageerror", lambda exc: page_errors.append(str(exc)))
    page.set_default_timeout(10_000)
    page.goto(url)
    expect(page.locator("#runtime-label")).to_have_text("pi runtime")
    print("Chromium connected to Pi workbench", flush=True)

    def check(label, ok):
        print(f"{'PASS' if ok else 'FAIL'} {label}", flush=True)
        if not ok:
            failures.append(label)

    def call(endpoint, trigger, status=200):
        with page.expect_response(lambda r: r.url.endswith("/api/" + endpoint), timeout=120_000) as event:
            trigger()
        response = event.value
        assert response.status == status, (endpoint, response.status, response.text()[:500])
        return response.json()

    def download(selector, filename):
        with page.expect_download() as event:
            page.locator(selector).click()
        path = out / filename
        event.value.save_as(path)
        return path

    def exported(label, revision):
        page.locator(f'[data-open="{revision}"]').click()
        expect(page.locator("#version")).to_have_value(str(revision))
        q = json.loads(download("#json", label + ".json").read_text())
        draft = download("#email-file", label + ".txt").read_text()
        pdf = " ".join(" ".join(p.extract_text().split()) for p in PdfReader(download("#pdf", label + ".pdf")).pages)
        assert q["revision"] == revision and q["reply_email_draft"] == draft
        total = f'{q["grand_total"]:,.2f}'
        panel = page.locator("#panel-content").inner_text()
        check(label + " PDF, draft and UI totals agree",
              all(total in text for text in (draft, pdf, panel)) and
              all(q["quote_no"] in text for text in (draft, pdf, page.locator("#version option:checked").inner_text())))
        check(label + " PDF commercial terms have separate entries",
              any(a.startswith("Quotation validity:") for a in q["assumptions"]) and
              "Quotation validity: 30 calendar days" in pdf and ").Quotation" not in pdf)
        check(label + " buyer draft has no internal dispatch instructions", "INTERNAL NOTE" not in draft)
        check(label + " PDF includes customer, validity and every quoted or held part", all(
            text in pdf for text in [q["customer_name"], "30 days", *(l["part_no"] for l in q["quoted_lines"] + q["hold_lines"])]
        ))
        for l in q["quoted_lines"]:
            assert Decimal(str(l["final_unit_price"])) * l["qty"] == Decimal(str(l["line_total"]))
        assert sum(Decimal(str(l["line_total"])) for l in q["quoted_lines"]) == Decimal(str(q["grand_total"]))
        return q

    def open_review(kind):
        form = page.locator(f'form[data-item^="{kind}:"]')
        item = form.locator("..")
        if item.get_attribute("open") is None:
            item.locator("summary").click()
        return form

    email = (samples / "rfq_email.txt").read_text()
    page.locator("#message").fill(email)
    call("quote", page.locator(".send").click)
    q1 = exported("email-r1", 1)
    check("pasted email, sample cost and holds", q1["grand_total"] == 74684 and q1["quoted_lines"][0]["unit_cost"] == 21.2
          and [l["part_no"] for l in q1["hold_lines"]] == ["SPC-050", "HSG-400"])
    assert q1["execution_metadata"]["execution_mode"] == "pi" and q1["execution_metadata"]["llm_usage"]
    page.locator('[data-view=policy]').click()
    page.locator('[name=target_gross_margin]').fill("20")
    projected = call("policy-reprice", page.get_by_text("Recalculate What-If", exact=True).click)
    expect(page.locator("#preview")).to_contain_text(f'{projected["quotation_result"]["grand_total"]:,.2f}')
    check("policy preview preserves revision", projected["quotation_result"]["grand_total"] < 74684 and page.locator("#version option").count() == 1)
    page.locator('[data-view=trace]').click()
    parity = call("parity", page.locator("#parity").click)
    check("built-in parity compares real email and Office samples", parity["passed"])
    expect(page.locator("#panel-content")).to_contain_text("Execution trace")
    check("Pi token and cost display acknowledges unmetered usage", "Partial" in page.locator("#panel-content").inner_text()
          and "USD 0.000000" not in page.locator("#panel-content").inner_text() and "Unavailable" in page.locator("#panel-content").inner_text())
    page.locator("#close").click()

    page.locator("#new").click()
    page.locator("#files").set_input_files([samples / "part_list.xlsx", samples / "part_spec.pptx"])
    call("quote", page.locator(".send").click)
    qdocs = exported("office-r1", 1)
    def pricing(q):
        return [(l["part_no"], l["qty"], l["status"], l["unit_cost"], l["discount_pct"], l["final_unit_price"], l["line_total"])
                for l in q["quoted_lines"] + q["hold_lines"]]
    check("actual PDF and email runs agree line by line across formats", qdocs["grand_total"] == q1["grand_total"] and pricing(qdocs) == pricing(q1))
    page.locator("#close").click()
    page.locator(".session").nth(1).click()

    page.locator("#files").set_input_files(samples / "drawing_CVR-310_RevB.pdf")
    call("followup/files", page.locator(".send").click)
    q2 = exported("drawing-r2", 2)
    flag = next(f for f in q2["review_flags"] if f["category"] == "DATA_CONFLICT")
    check("supplemental drawing flags 800 vs 1,000, retains six review items", set(flag["quantity_choices"]) == {800, 1000}
          and len(q2["review_flags"]) == 6 and "800" in q2["reply_email_draft"] and q2["grand_total"] == 74684)
    page.screenshot(path=out / "workbench.png")
    page.locator("#close").click()

    def decide(category, op, value, revision):
        form = open_review(category)
        field = form.locator('[name=value]')
        if field.evaluate("el => el.tagName") == "SELECT":
            field.select_option(value)
        else:
            field.fill(value)
        data = call("review", form.locator(f'button[value="{op}"]').click)
        expect(page.locator(f'[data-open="{revision}"]')).to_be_visible()
        return data["quotation_result"]

    three = decide("DATA_CONFLICT", "confirm_qty", "800", 3)
    check("conflict confirmation reprices tier and resolves flag", three["grand_total"] == 65990 and
          next(l for l in three["quoted_lines"] if l["part_no"] == "CVR-310")["discount_pct"] == 5)
    field = open_review("MISSING_QTY").locator("input")
    check("missing quantity has no invented default", field.input_value() == "")
    four = decide("MISSING_QTY", "confirm_qty", "237", 4)
    check("buyer quantity releases only that hold", [l["part_no"] for l in four["hold_lines"]] == ["HSG-400"])
    five = decide("OUT_OF_SPEC", "record_price", "320", 5)
    check("engineering list price releases final hold", not five["hold_lines"] and five["quoted_lines"][-1]["list_unit_price"] == 320)
    form = open_review("DISCOUNT_APPROVAL")
    form.locator("input").fill("10")
    preview = call("review", form.locator('[value=preview_discount]').click)["discount_preview"]
    expect(form.locator("output")).to_contain_text("remains current")
    check("discount preview leaves R5 unchanged and respects unknown engineering cost",
          preview["requested_gross_margin_pct"] is None and page.locator("[data-open]").count() == 5)
    six = decide("DISCOUNT_APPROVAL", "approve_discount", "10", 6)
    q6 = exported("manager-r6", 6)
    assert q6["grand_total"] == six["grand_total"] and q6["approval_status"] == "PENDING_SALES_MANAGER"
    check("approved 10% agrees with preview, separate large-quote approval remains",
          all(l["discount_pct"] == 10 for l in six["quoted_lines"]) and q6["grand_total"] == preview["requested_revenue_myr"]
          and {f["category"] for f in six["review_flags"]} == {"HIGH_VALUE_APPROVAL", "DELIVERY_RISK"})
    page.locator("#version").select_option("1")
    historic = json.loads(download("#json", "historical-r1.json").read_text())
    check("historical R1 survives revisions", historic == q1)
    page.reload()
    expect(page.locator('[data-open="6"]')).to_be_visible()
    page.locator("#message").fill("Why is this quotation pending Sales Manager sign-off?")
    read_only = call("followup", page.locator(".send").click)
    check("Pi follow-up after reload preserves quote and revision",
          read_only["quotation_result"]["revision"] == 6 and not read_only["actions_taken"]
          and read_only["quotation_result"]["grand_total"] == q6["grand_total"])
    expect(page.locator("#turns")).to_contain_text("No quote changes.")

    blank = out / "blank-input.pdf"
    pdf = PdfWriter()
    pdf.add_blank_page(width=200, height=200)
    pdf.write(blank)
    page.locator("#files").set_input_files(blank)
    call("followup/files", page.locator(".send").click, 422)
    expect(page.locator(".failed-turn")).to_contain_text("text layer")
    page.locator("[data-restore]").click()
    expect(page.locator("#attachments")).to_contain_text(blank.name)
    check("invalid upload restores draft and preserves last good revision", page.locator("[data-open]").count() == 6)
    check("no unhandled browser exceptions", not page_errors)
    return failures


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8080")
    parser.add_argument("--samples", type=Path, default=Path("sample_inputs"))
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 900}, accept_downloads=True)
        try:
            problems = run(page, args.url, args.samples, args.out)
        except Exception:
            page.screenshot(path=args.out / "failure.png")
            raise
        browser.close()
    if problems:
        raise SystemExit("\n".join(problems))
