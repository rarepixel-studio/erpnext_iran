import re

import frappe
from frappe import _

from erpnext_iran.utils.settings import get_settings
from erpnext_iran.utils.validators import (
	get_bank_from_iban,
	is_valid_card_number,
	is_valid_iban,
	normalize_card_number,
	normalize_iban,
)


def validate_bank_account(doc, method=None):
	_validate_iban(doc)
	_validate_card_number(doc)


def _validate_card_number(doc):
	value = doc.get("ir_card_number")
	if value is None or value == "":
		return
	if not str(value).strip():
		doc.ir_card_number = None
		return
	# Only the unchanged mask from this record may pass without the full number.
	if re.fullmatch(r"\*{12}[0-9]{4}", str(value)) and not doc.has_value_changed("ir_card_number"):
		return
	if not is_valid_card_number(value):
		frappe.throw(_("Enter a valid 16-digit bank card number."))
	doc.ir_card_number = "*" * 12 + normalize_card_number(value)[-4:]


def _validate_iban(doc):
	if not doc.get("iban"):
		return
	doc.iban = normalize_iban(doc.iban)
	if not doc.iban.startswith("IR") or not get_settings().validate_iban:
		return
	if not is_valid_iban(doc.iban):
		frappe.throw(_("IBAN (Sheba) {0} is not valid").format(doc.iban), title=_("Invalid IBAN"))

	bank_name = get_bank_from_iban(doc.iban)
	if bank_name and doc.get("bank") and bank_name not in doc.bank:
		frappe.msgprint(
			_("This IBAN belongs to {0}, but the selected bank is {1}").format(bank_name, doc.bank),
			indicator="orange",
			alert=True,
		)
