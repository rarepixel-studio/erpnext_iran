"""Build the Moadian invoice JSON (header / body / payments) from a Sales Invoice.

Field names follow the Tax Organization's invoice schema. Amounts are in Rial (company
currency) and rounded to integers. compute_invoice_lines() is shared with the print format.
"""

import json

PERSON_TYPE_CODES = {
	"Natural Person": 1,
	"Legal Entity": 2,
	"Civil Partnership": 3,
	"Foreign National": 4,
}
END_CONSUMER = 5


def _flt(value):
	try:
		return float(value or 0)
	except (TypeError, ValueError):
		return 0.0


def _rial(value):
	return int(round(_flt(value)))


class InvoiceTaxError(ValueError):
	"""The recorded taxes cannot be represented safely on the official invoice."""


def _legacy_details(tax, by_code, fallback):
	"""v15 stores [rate, base amount] by item code, combining repeated codes."""
	detail = tax.get("item_wise_tax_detail")
	if isinstance(detail, str):
		try:
			detail = json.loads(detail)
		except ValueError:
			detail = None
	if not isinstance(detail, dict):
		if fallback is None:
			raise InvoiceTaxError("Missing or invalid item-wise tax details on the posted invoice")
		detail = dict.fromkeys(by_code, fallback)

	for key, value in detail.items():
		if key not in by_code:
			raise InvoiceTaxError("Item-wise tax detail refers to an unknown invoice row")
		rows = by_code[key]
		if isinstance(value, (list, tuple)):
			if not value:
				raise InvoiceTaxError("Missing or invalid item-wise tax details on the posted invoice")
			rate = _flt(value[0])
			if len(rows) == 1 and len(value) > 1:
				yield rows[0][0], rate, _flt(value[1])
				continue
		else:
			rate = _flt(value)
		# Never apply a combined amount to every occurrence of the same code.
		if tax.get("charge_type") not in (None, "On Net Total"):
			raise InvoiceTaxError("Cannot split a charge across repeated invoice items")
		for index, net in rows:
			yield index, rate, net * rate / 100


def _taxes_by_item(doc, vat_account, default_vat_rate):
	"""Return (VAT rate, VAT amount, other charges) per item in company currency."""
	items, taxes = doc.get("items") or [], doc.get("taxes") or []
	details = doc.get("item_wise_tax_details")
	if details is None:
		by_code = {}
		for index, row in enumerate(items):
			key = row.get("item_code") or row.get("item_name")
			by_code.setdefault(key, []).append((index, _flt(row.get("base_net_amount"))))
	else:  # v16 includes ERPNext's row-level rounding adjustments
		indices = {row.get("name"): i for i, row in enumerate(items)}
		by_tax = {tax.get("name"): [] for tax in taxes}
		for detail in details:
			item, tax = detail.get("item_row"), detail.get("tax_row")
			if not item or item not in indices or not tax or tax not in by_tax:
				raise InvoiceTaxError("Item-wise tax detail refers to an unknown invoice row")
			by_tax[tax].append((indices[item], _flt(detail.get("rate")), _flt(detail.get("amount"))))

	result = [(0.0, 0.0, 0.0) for _ in items]
	for tax in taxes:
		account = tax.get("account_head")
		if not account or not vat_account:
			raise InvoiceTaxError("Set the VAT Output Account for this company and check the invoice tax accounts")
		is_vat = account == vat_account
		if details is None:
			# Only a draft VAT row can fall back to today's rate.
			fallback = default_vat_rate if is_vat and not doc.get("docstatus") else None
			entries = _legacy_details(tax, by_code, fallback)
		else:
			entries = by_tax[tax.get("name")]

		row_total = 0
		for index, rate, amount in entries:
			row_total += amount
			vat_rate, vat_amount, other = result[index]
			if is_vat:
				if amount and tax.get("charge_type") in ("Actual", "On Item Quantity"):
					raise InvoiceTaxError("A fixed or per-unit charge cannot be reported as a VAT percentage")
				result[index] = (vat_rate + rate, vat_amount + amount, other)
			else:
				result[index] = (vat_rate, vat_amount, other + amount)

		recorded = tax.get("base_tax_amount_after_discount_amount")
		if recorded is not None and _rial(row_total) != _rial(recorded):
			raise InvoiceTaxError("Item-wise taxes do not match the invoice tax row")
	return result


def compute_invoice_lines(doc, default_vat_rate=0, *, vat_account=None):
	taxes = _taxes_by_item(doc, doc.get("ir_vat_output_account") or vat_account, default_vat_rate)
	lines = []
	for row, (vat_rate, amount, other) in zip(doc.get("items") or [], taxes):
		qty = abs(_flt(row.get("qty")))
		after_discount = abs(_rial(row.get("base_net_amount")))
		unit_price = abs(_flt(row.get("base_price_list_rate"))) or abs(_flt(row.get("base_rate")))
		before_discount = _rial(qty * unit_price)
		if before_discount < after_discount:
			# priced above list (margin) or no list price: no discount to report
			before_discount = after_discount
			unit_price = after_discount / qty if qty else 0
		discount = before_discount - after_discount

		vat_amount = abs(_rial(amount))
		is_return = doc.get("is_return") or _flt(row.get("base_net_amount")) < 0
		other_charges = -_rial(other) if is_return else _rial(other)

		lines.append(
			{
				"idx": row.get("idx"),
				"item_code": row.get("item_code"),
				"description": row.get("item_name") or row.get("description"),
				"stuff_id": row.get("ir_stuff_id"),
				"uom": row.get("uom"),
				"unit_code": row.get("ir_moadian_unit_code"),
				"qty": qty,
				"unit_price": _rial(unit_price),
				"before_discount": before_discount,
				"discount": discount,
				"after_discount": after_discount,
				"vat_rate": vat_rate,
				"vat_amount": vat_amount,
				"other_charges": other_charges,
				"total": after_discount + vat_amount + other_charges,
			}
		)
	recorded_tax = doc.get("base_total_taxes_and_charges")
	if recorded_tax is not None and (doc.get("item_wise_tax_details") is not None or doc.get("docstatus")):
		if sum(line["vat_amount"] + line["other_charges"] for line in lines) != abs(_rial(recorded_tax)):
			raise InvoiceTaxError("Line taxes and charges do not match the invoice tax total")
	grand_total = doc.get("base_grand_total")
	if doc.get("docstatus") and grand_total is not None:
		if sum(line["total"] for line in lines) != abs(_rial(grand_total)):
			raise InvoiceTaxError("Invoice lines do not match the posted grand total")
	return lines


def compute_totals(lines):
	totals = {
		key: sum(line[key] for line in lines)
		for key in ("before_discount", "discount", "after_discount", "vat_amount", "other_charges", "total")
	}
	return totals


def build_payload(invoice, seller, buyer, lines, tax_id, timestamp_ms, invoice_type=1, reference_tax_id=None):
	"""invoice/seller/buyer are plain dicts; see moadian.api for how they are filled."""
	if any(line["other_charges"] for line in lines):
		raise InvoiceTaxError("Moadian export does not support separate non-VAT charges on this invoice")
	totals = compute_totals(lines)
	paid = min(_rial(invoice.get("paid_amount")), totals["total"])
	credit = totals["total"] - paid
	settlement = 1 if credit == 0 else (2 if paid == 0 else 3)

	header = {
		"taxid": tax_id,
		"indatim": timestamp_ms,
		"indati2m": timestamp_ms,
		"inty": int(invoice_type),
		"inno": tax_id[11:21] if tax_id else None,
		"irtaxid": reference_tax_id,
		"inp": 1,
		"ins": int(invoice.get("subject") or 1),
		"tins": seller.get("tax_code"),
		"tprdis": totals["before_discount"],
		"tdis": totals["discount"],
		"tadis": totals["after_discount"],
		"tvam": totals["vat_amount"],
		"todam": 0,
		"tbill": totals["total"],
		"setm": settlement,
		"cap": paid,
		"insp": credit,
	}
	if int(invoice_type) == 1:
		header.update(
			{
				"tob": PERSON_TYPE_CODES.get(buyer.get("person_type"), END_CONSUMER),
				"bid": buyer.get("national_id"),
				"tinb": buyer.get("economic_code") or buyer.get("national_id"),
				"bpc": buyer.get("postal_code"),
			}
		)

	body = [
		{
			"sstid": line["stuff_id"],
			"sstt": line["description"],
			"am": line["qty"],
			"mu": line["unit_code"],
			"fee": line["unit_price"],
			"prdis": line["before_discount"],
			"dis": line["discount"],
			"adis": line["after_discount"],
			"vra": line["vat_rate"],
			"vam": line["vat_amount"],
			"tsstam": line["total"],
		}
		for line in lines
	]
	return {"header": header, "body": body, "payments": []}


def validate_payload(payload):
	"""Return a list of problems that would make the Tax Organization reject the invoice."""
	problems = []
	header = payload["header"]
	if not header.get("taxid") or len(header["taxid"]) != 22:
		problems.append("Tax ID missing or not 22 characters")
	if not header.get("tins"):
		problems.append("Seller economic code / national ID missing")
	if header.get("inty") == 1 and not header.get("bid") and not header.get("tinb"):
		problems.append("Buyer national ID or economic code missing (invoice type 1)")
	if header.get("ins") in (2, 3, 4) and not header.get("irtaxid"):
		problems.append("Reference tax ID required for correction, cancellation or return")
	for i, row in enumerate(payload["body"], start=1):
		if not row.get("sstid") or len(str(row["sstid"])) != 13:
			problems.append(f"Row {i}: 13 digit goods/service ID missing")
		if not row.get("mu"):
			problems.append(f"Row {i}: Moadian unit code missing on UOM")
	return problems
