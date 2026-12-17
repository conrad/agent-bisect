"""Builds repo/invoices (the agent's starting code) from solution/invoices by applying bugs.

Each bug is independent, so difficulty can be tuned by choosing which ones to apply:
    uv run spike/tasks/invoices/bugs.py            # all bugs
    uv run spike/tasks/invoices/bugs.py --skip B7 B12
The agent never sees this file: its workspace is a copy of repo/ only.
"""

import argparse
import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parent
PKG = "invoices"

# id: (file, old text, new text, which tests catch it)
BUGS: dict[str, tuple[str, str, str, str]] = {
    "B1": ("models.py", "return round_cents(self.unit_price * self.qty)",
           "return round_cents(self.unit_price) * self.qty", "hidden: round the product"),
    "B2": ("discounts.py", "groups = line.qty // (self.buy + self.free)",
           "groups = line.qty // self.buy", "visible: buy two get one"),
    "B3": ("discounts.py", "return round_cents(remaining * self.percent / 100)",
           "return round_cents(line.amount * self.percent / 100)", "hidden: category percent after buy-x"),
    "B4": ("discounts.py", """    ordered: list = [d for d in discounts if isinstance(d, PercentOff)]
    ordered += [d for d in discounts if isinstance(d, FixedOff)]""",
           "    ordered: list = [d for d in discounts if isinstance(d, (PercentOff, FixedOff))]",
           "hidden: percent before fixed"),
    "B5": ("discounts.py", "base >= d.min_spend", "base > d.min_spend", "hidden: coupon minimum is inclusive"),
    "B6": ("discounts.py", "ordered.append(FixedOff(max(c.amount for c in coupons)))",
           "ordered += [FixedOff(c.amount) for c in coupons]", "hidden: only the best coupon"),
    "B7": ("discounts.py", "remaining -= min(d.amount, remaining)", "remaining -= d.amount",
           "hidden: fixed discount capped"),
    "B8": ("totals.py", "last = max(i for i, w in enumerate(weights) if w > 0)", "last = len(weights) - 1",
           "hidden: remainder goes to last line with a net amount"),
    "B9": ("totals.py", "else round_cents(taxable * rate_for(line.category))",
           "else taxable * rate_for(line.category)", "hidden: tax rounded per line"),
    "B10": ("totals.py", "taxable = net - share", "taxable = net", "visible: percent discount reduces tax"),
    "B11": ("totals.py", "waived = bool(shipping) and goods >= FREE_SHIPPING_THRESHOLD",
            "waived = bool(shipping) and sum(amounts, Decimal(0)) >= FREE_SHIPPING_THRESHOLD",
            "hidden: free shipping uses goods total"),
    "B12": ("tax.py", "return max((rate_for(c) for c in categories), default=Decimal(0))",
            'return rate_for("standard")', "hidden: shipping taxed at highest line rate"),
    "B13": ("totals.py", """    for line in lines:
        rate_for(line.category)  # unknown categories are rejected, even on exempt invoices

""", "", "hidden: exempt invoice still validates categories"),
    "B14": ("render.py", 'text = f"{abs(amount):,.2f}"', 'text = f"{abs(amount):.2f}"',
            "hidden: thousands separators"),
    "B15": ("render.py", 'label = label[:LEFT - 2] + "…"', 'label = label[:LEFT - 1] + "…"',
            "hidden: long labels leave a space"),
    "B16": ("models.py", "if self.qty < 1:", "if self.qty < 0:", "hidden: qty zero rejected"),
    "B17": ("render.py", 'return f"({text})" if amount < 0 else text', 'return f"-{text}" if amount < 0 else text',
            "hidden: negatives in parentheses"),
    "B18": ("render.py", "if invoice.shipping:", 'if b["shipping"]:', "hidden: waived shipping shows FREE"),
}


def build(skip: set[str]) -> None:
    src, dst = HERE / "solution" / PKG, HERE / "repo" / PKG
    shutil.rmtree(dst, ignore_errors=True)
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__"))
    for bug_id, (fname, old, new, _) in BUGS.items():
        if bug_id in skip:
            continue
        f = dst / fname
        text = f.read_text()
        assert text.count(old) == 1, f"{bug_id}: anchor not found exactly once in {fname}"
        f.write_text(text.replace(old, new))
    print(f"applied: {sorted(set(BUGS) - skip)}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip", nargs="*", default=[])
    build(set(ap.parse_args().skip))
