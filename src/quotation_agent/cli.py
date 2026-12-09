"""CLI entrypoint for running the CNC AI Quotation Agent locally or against AgentCore."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from quotation_agent.graph import run_quotation_workflow
from quotation_agent.pdf_generator import save_quotation_pdf


def main() -> None:
    parser = argparse.ArgumentParser(description="Run CNC AI Quotation Agent on RFQ inputs")
    parser.add_argument("files", nargs="+", help="Input RFQ file paths (.txt, .xlsx, .pptx, .pdf)")
    parser.add_argument("--out-dir", default="outputs", help="Directory for generated PDF, email draft, and review JSON")
    parser.add_argument("--quote-date", default=None, help="Optional fixed YYYY-MM-DD quote date")
    args = parser.parse_args()

    paths = [Path(f) for f in args.files]
    rfq, result = run_quotation_workflow(file_paths=paths, quote_date=args.quote_date)

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    pdf_path = save_quotation_pdf(result, out_dir / f"{result.quote_no}.pdf")
    email_path = out_dir / f"{result.quote_no}_reply_email.txt"
    review_path = out_dir / f"{result.quote_no}_review.json"

    email_path.write_text(result.reply_email_draft, encoding="utf-8")
    review_path.write_text(
        json.dumps(
            {
                "quote_no": result.quote_no,
                "rfq_id": result.rfq_id,
                "approval_status": result.approval_status.value,
                "grand_total_myr": result.grand_total,
                "quoted_lines": [l.model_dump(mode="json") for l in result.quoted_lines],
                "hold_lines": [h.model_dump(mode="json") for h in result.hold_lines],
                "review_flags": [f.model_dump(mode="json") for f in result.review_flags],
                "execution_metadata": result.execution_metadata,
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    print(f"Quote No:        {result.quote_no}")
    print(f"Approval Status: {result.approval_status.value}")
    print(f"Grand Total:     MYR {result.grand_total:,.2f} ({len(result.quoted_lines)} quoted, {len(result.hold_lines)} on hold)")
    print(f"Review Flags:    {len(result.review_flags)}")
    print(f"Saved PDF:       {pdf_path}")
    print(f"Saved Email:     {email_path}")
    print(f"Saved Review:    {review_path}")


if __name__ == "__main__":
    main()
