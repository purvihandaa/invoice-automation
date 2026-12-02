"""Build mock model responses from the test invoice specifications."""
from copy import deepcopy
from unittest.mock import patch

from app import extract
from scripts.generate_data import BUYER, compute, tax_mode_for


def invoice_response(spec):
    inv = deepcopy(spec)
    vendor = inv["vendor"]
    bank = inv.get("bank") or vendor
    inclusive = inv.get("inclusive", False)
    amounts = compute(inv["lines"], inv.get("tax_mode") or tax_mode_for(vendor), inclusive)
    taxes = []
    for kind in ("cgst", "sgst", "igst"):
        if amounts[kind] is not None:
            taxes.append(dict(type=kind.upper(), rate=18 if kind == "igst" else 9, amount=amounts[kind]))
    if inclusive:
        taxes.append(dict(type="IGST", rate=18, amount=amounts["tax"]))
    lines = [dict(item_code=row["code"], description=row["desc"], qty=row["qty"], unit_price=row["rate"],
                  amount=row["amount"], unit=None) for row in inv["lines"]]
    result = dict(vendor_name=vendor["name"], vendor_gstin=vendor["gstin"], buyer_gstin=BUYER["gstin"],
                  invoice_number=inv["invoice_no"], invoice_date=inv["date"], po_reference=inv["po_ref"],
                  currency="INR", tax_inclusive=inclusive, subtotal=None if inclusive else amounts["subtotal"],
                  total=inv.get("override_total", amounts["total"]), balance_due=None, unreadable=[],
                  lines=lines, taxes=taxes, bank_account_no=bank["account_no"], bank_ifsc=bank["ifsc"],
                  bank_name=bank["bank_name"])
    evidence = [dict(field=k, page=1, text=str(v)) for k, v in result.items() if v is not None]
    evidence.extend(dict(field=f"lines.{i}", page=1, text=str(row)) for i, row in enumerate(lines))
    evidence.extend(dict(field=f"taxes.{i}", page=1, text=str(row)) for i, row in enumerate(taxes))
    return dict(result, evidence=evidence)


def model_response(spec, *, scanned=False):
    def read(pages, model):
        assert pages and all(image.startswith(b"\x89PNG") for image, _, _ in pages)
        if scanned:
            assert pages[0][2] in ("ocr", "image only")
        return invoice_response(spec)

    return patch.multiple(extract, llm_provider=lambda: "openai", openai_invoice=read)
