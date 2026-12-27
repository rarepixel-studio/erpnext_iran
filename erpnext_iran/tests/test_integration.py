"""End-to-end tests against a real ERPNext site.

    bench --site <site> run-tests --module erpnext_iran.tests.test_integration
"""

import unittest

try:
	import frappe
	from frappe.tests.utils import FrappeTestCase
except ImportError:
	raise unittest.SkipTest("frappe is not installed") from None

from erpnext.controllers.accounts_controller import get_taxes_and_charges
from frappe import _
from frappe.utils import getdate

from erpnext_iran.moadian.api import get_moadian_payload
from erpnext_iran.setup.api import setup_company
from erpnext_iran.setup.chart_of_accounts import get_account
from erpnext_iran.utils.jalali import format_jalali

COMPANY = "شرکت آزمایشی ایران"
ABBR = "IRT"
VALID_NATIONAL_CODE = "0499370899"
VALID_IBAN = "IR820540102680020817909002"


def iran_country():
	return frappe.db.get_value("Country", {"code": "ir"}, "name")


CUSTOMER_GROUP = "IR Test Customers"
ITEM_GROUP = "IR Test Items"


def ensure_groups():
	"""A site created without the setup wizard only has the (group) root nodes."""
	if not frappe.db.exists("Customer Group", CUSTOMER_GROUP):
		frappe.get_doc(
			{"doctype": "Customer Group", "customer_group_name": CUSTOMER_GROUP,
			 "parent_customer_group": "All Customer Groups"}
		).insert()  # fmt: skip
	if not frappe.db.exists("Item Group", ITEM_GROUP):
		frappe.get_doc(
			{"doctype": "Item Group", "item_group_name": ITEM_GROUP, "parent_item_group": "All Item Groups"}
		).insert()


def ensure_company():
	if frappe.db.exists("Company", COMPANY):
		return frappe.get_doc("Company", COMPANY)
	company = frappe.get_doc(
		{
			"doctype": "Company",
			"company_name": "شركت آزمايشي ايران",  # Arabic Kaf/Yeh on purpose
			"abbr": ABBR,
			"country": iran_country(),
			"default_currency": "IRR",
			"ir_economic_code": "411111111111",
			"ir_moadian_memory_id": "A1B2C3",
		}
	).insert()
	return company


class TestIranLocalization(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		settings = frappe.get_doc("Iran Localization Settings")
		settings.moadian_enabled = 1
		settings.moadian_memory_id = "A1B2C3"
		settings.save()
		ensure_groups()
		cls.company = ensure_company()
		if not get_account(COMPANY, "110101"):
			setup_company(
				COMPANY,
				apply_chart=1,
				create_taxes=1,
				vat_rate=10,
				jalali_year=1405,
				create_holiday_list=1,
			)

	def test_custom_fields_and_settings(self):
		for doctype, fieldname in [
			("Customer", "ir_national_id"),
			("Supplier", "ir_economic_code"),
			("Company", "ir_moadian_memory_id"),
			("Bank Account", "ir_card_number"),
			("Item", "ir_stuff_id"),
			("UOM", "ir_moadian_unit_code"),
			("Sales Invoice", "ir_tax_id"),
			("Sales Invoice Item", "ir_stuff_id"),
		]:
			self.assertTrue(frappe.get_meta(doctype).has_field(fieldname), f"{doctype}.{fieldname}")
		self.assertEqual(frappe.db.get_value("Currency", "IRR", "number_format"), "#,###")
		self.assertEqual(frappe.db.get_value("Currency", "IRR", "enabled"), 1)

	def test_warehouses_and_system_defaults(self):
		from erpnext_iran.setup.localization import apply_system_defaults, rename_default_warehouses

		rename_default_warehouses(COMPANY)
		names = set(frappe.get_all("Warehouse", filters={"company": COMPANY}, pluck="warehouse_name"))
		self.assertTrue({"همه انبارها", "انبار اصلی", "انبار محصول", "کالای در راه"} <= names, names)
		stores = frappe.db.get_value("Warehouse", {"company": COMPANY, "warehouse_name": "انبار اصلی"})
		self.assertEqual(frappe.db.get_value("Warehouse", stores, "parent_warehouse"), f"همه انبارها - {ABBR}")
		self.assertEqual(rename_default_warehouses(COMPANY), [])  # idempotent

		# record already Tehran but site defaults stale: the form would show the stale value
		frappe.db.set_single_value("System Settings", "time_zone", "Asia/Tehran")
		frappe.db.set_default("time_zone", "America/New_York")
		apply_system_defaults()
		fields = ["time_zone", "currency", "date_format", "first_day_of_the_week", "country"]
		values = frappe.db.get_values("System Settings", "System Settings", fields)[0]
		self.assertEqual(tuple(values), ("Asia/Tehran", "IRR", "yyyy-mm-dd", "Saturday", "Iran"))
		# what the System Settings form loads
		from frappe.core.doctype.system_settings.system_settings import load

		loaded = load()["defaults"]  # only Select / Data fields (time zone, date format, week start)
		for fieldname, value in zip(fields, values):
			if fieldname in loaded:
				self.assertEqual(loaded[fieldname], value, fieldname)
		self.assertEqual(loaded["time_zone"], "Asia/Tehran")
		self.assertEqual(frappe.db.get_default("country"), "Iran")

	def test_profit_and_loss_by_jalali_month(self):
		from erpnext.accounts.report.balance_sheet import balance_sheet
		from erpnext.accounts.report.cash_flow import cash_flow
		from erpnext.accounts.report.profit_and_loss_statement import profit_and_loss_statement

		from erpnext_iran.overrides import report_periods

		report_periods.apply()
		filters = frappe._dict(
			company=COMPANY,
			filter_based_on="Fiscal Year",
			period_start_date="2026-03-21",
			period_end_date="2027-03-20",
			from_fiscal_year="1405",
			to_fiscal_year="1405",
			periodicity="Monthly",
			presentation_currency="IRR",
		)
		# Post on both sides of the Mehr/Aban boundary, independent of the demo invoice's date.
		cash, services = (get_account(COMPANY, n) for n in ("110101", "4102"))
		for date, amount in (("2026-10-22", 100_000), ("2026-10-23", 200_000)):
			je = frappe.new_doc("Journal Entry")
			je.update({"company": COMPANY, "posting_date": date})
			je.append("accounts", {"account": cash, "debit_in_account_currency": amount})
			je.append("accounts", {"account": services, "credit_in_account_currency": amount})
			je.insert().submit()

		columns, data = profit_and_loss_statement.execute(frappe._dict(filters))[:2]
		period_columns = [c for c in columns if c["fieldname"].startswith("j1405_")]
		self.assertEqual(len(period_columns), 12)
		self.assertEqual(period_columns[0]["label"], "فروردین 1405")
		self.assertEqual(period_columns[7]["label"], "آبان 1405")

		income = next(r for r in data if r.get("account") == services)
		self.assertEqual(income["j1405_07"], 100_000)
		self.assertEqual(income["j1405_08"], 200_000)
		self.assertAlmostEqual(sum(income[c["fieldname"]] for c in period_columns), income["total"], places=2)

		for report in (balance_sheet, cash_flow):
			with self.subTest(report=report.__name__):
				columns = report.execute(frappe._dict(filters, accumulated_values=1))[0]
				self.assertEqual(sum(c["fieldname"].startswith("j1405_") for c in columns), 12)

		# switched off: ERPNext's own Gregorian months
		frappe.db.set_single_value("Iran Localization Settings", "jalali_report_periods", 0)
		frappe.clear_document_cache("Iran Localization Settings", "Iran Localization Settings")
		for report in (profit_and_loss_statement, balance_sheet, cash_flow):
			with self.subTest(report=report.__name__, jalali=False):
				columns = report.execute(frappe._dict(filters, accumulated_values=1))[0]
				self.assertFalse([c for c in columns if c["fieldname"].startswith("j1405_")])
				self.assertIn("apr_2026", [c["fieldname"] for c in columns])
		frappe.db.set_single_value("Iran Localization Settings", "jalali_report_periods", 1)
		frappe.clear_document_cache("Iran Localization Settings", "Iran Localization Settings")

	def test_jalali_periods_split_at_fiscal_year_end(self):
		from inspect import signature
		from unittest.mock import patch

		from erpnext.accounts.report import financial_statements

		from erpnext_iran.overrides import report_periods

		report_periods.apply()
		if "split_on_fiscal_year" not in signature(report_periods._original).parameters:
			self.skipTest("This ERPNext release does not split periods at fiscal year end")

		# A December year end divides Dey into two columns. Keep both closing balances.
		def fiscal_year(date, company=None):
			year = getdate(date).year
			return str(year), getdate(f"{year}-01-01"), getdate(f"{year}-12-31")

		args = (None, None, "2026-12-22", "2027-02-19", "Date Range", "Monthly")
		with (
			patch.object(financial_statements, "get_fiscal_year", fiscal_year),
			patch("erpnext.accounts.utils.get_fiscal_year", fiscal_year),
		):
			periods = financial_statements.get_period_list(*args, accumulated_values=True, split_on_fiscal_year=True)
			whole = financial_statements.get_period_list(*args)

		self.assertEqual([p.key for p in whole], ["j1405_10", "j1405_11"])
		self.assertEqual([p.to_date_fiscal_year for p in periods], ["2026", "2027", "2027"])
		self.assertEqual([str(p.to_date) for p in periods], ["2026-12-31", "2027-01-20", "2027-02-19"])
		self.assertEqual(periods[1].from_date, getdate("2027-01-01"))
		self.assertEqual(len({p.key for p in periods}), 3)
		self.assertEqual(len({p.label for p in periods}), 3)
		self.assertEqual(periods[0].label, "دی 1405")

	def test_rial_found_by_persian_name(self):
		from frappe.desk.search import search_link

		results = search_link("Currency", "ریال", page_length=20)
		self.assertIn("IRR", [r["value"] for r in results])
		irr = next(r for r in results if r["value"] == "IRR")
		self.assertIn("ریال ایران", irr.get("description") or "")
		self.assertTrue(frappe.db.exists("Print Format", "IR Official Invoice"))

	def test_translations_win_over_other_apps(self):
		from frappe.translate import get_translations_from_apps

		from erpnext_iran.install import keep_translations_last

		keep_translations_last()
		self.assertEqual(frappe.get_installed_apps()[-1], "erpnext_iran")
		translations = get_translations_from_apps("fa")
		self.assertEqual(translations["Batch No"], "شماره بچ")  # machine translation in ERPNext
		self.assertEqual(translations["Bimonthly"], "دوماهه")  # and in Frappe HR

	def test_company_name_normalized(self):
		# created with Arabic letters; both the record ID and the name must be Persian
		self.assertEqual(self.company.name, COMPANY)
		self.assertEqual(self.company.company_name, COMPANY)
		self.assertEqual(frappe.db.get_value("Company", COMPANY, "ir_person_type"), "Legal Entity")

	def test_chart_and_defaults(self):
		accounts = frappe.get_all("Account", filters={"company": COMPANY}, pluck="account_number")
		self.assertIn("110401", accounts)
		self.assertIn("210201", accounts)
		company = frappe.get_doc("Company", COMPANY)
		self.assertEqual(company.default_receivable_account, get_account(COMPANY, "110301"))
		self.assertEqual(company.default_payable_account, get_account(COMPANY, "210101"))
		self.assertEqual(company.default_income_account, get_account(COMPANY, "4101"))
		self.assertEqual(company.round_off_account, get_account(COMPANY, "5213"))
		for field, number, root, account_type in (
			("default_advance_received_account", "210301", "Liability", "Receivable"),
			("default_advance_paid_account", "110601", "Asset", "Payable"),
		):
			with self.subTest(field=field):
				self.assertEqual(company.get(field), get_account(COMPANY, number))
				account = frappe.get_doc("Account", company.get(field))
				self.assertEqual((account.root_type, account.account_type), (root, account_type))

	def test_tax_templates(self):
		template = frappe.get_doc("Sales Taxes and Charges Template", {"company": COMPANY})
		self.assertEqual(template.taxes[0].rate, 10)
		self.assertEqual(template.taxes[0].account_head, get_account(COMPANY, "210201"))
		self.assertTrue(frappe.db.exists("Purchase Taxes and Charges Template", {"company": COMPANY}))
		self.assertTrue(frappe.db.exists("Item Tax Template", {"company": COMPANY}))

	def test_fiscal_year_and_holidays(self):
		fy = frappe.get_doc("Fiscal Year", "1405")
		self.assertEqual(getdate(fy.year_start_date), getdate("2026-03-21"))
		self.assertEqual(getdate(fy.year_end_date), getdate("2027-03-20"))
		from erpnext_iran.setup.iran_calendar import add_iran_holidays, create_iran_holiday_list

		holiday_list = frappe.db.get_value("Company", COMPANY, "default_holiday_list")
		# a list made before the lunar holidays existed gets the missing days; running again adds none
		add_iran_holidays(holiday_list, 1405)
		self.assertEqual(add_iran_holidays(holiday_list, 1405), {"added": 0, "lunar_estimated": False})
		holidays = {
			str(h.holiday_date): h
			for h in frappe.get_all(
				"Holiday", filters={"parent": holiday_list}, fields=["holiday_date", "weekly_off", "description"]
			)
		}
		self.assertEqual(sum(1 for h in holidays.values() if not h.weekly_off), 26)  # official 1405 calendar
		self.assertEqual(holidays["2026-06-24"].description, "تاسوعای حسینی")  # 3 Tir 1405
		new_year = holidays["2026-03-21"].description  # 1 Farvardin: Nowruz and Eid al-Fitr
		self.assertIn("نوروز", new_year)
		self.assertIn("عید سعید فطر", new_year)
		self.assertEqual(holidays["2026-06-05"].weekly_off, 0)  # 15 Khordad, a Friday, counts as official

		# no official calendar for 1406 yet: estimated lunar days, marked as such
		estimated = frappe.get_all(
			"Holiday",
			filters={"parent": create_iran_holiday_list(1406), "description": ["like", "%پیش‌بینی%"]},
			pluck="holiday_date",
		)
		self.assertGreaterEqual(len(estimated), 16)

	def test_consecutive_jalali_fiscal_years(self):
		from erpnext_iran.setup.iran_calendar import create_jalali_fiscal_year
		from erpnext_iran.utils.jalali import jalali_year_range

		frappe.db.savepoint("manual_years")
		self.addCleanup(frappe.db.rollback, save_point="manual_years")
		for year in range(1403, 1411):
			with self.subTest(year=year):
				name = create_jalali_fiscal_year(year, COMPANY)
				self.assertEqual(create_jalali_fiscal_year(year, COMPANY), name)
				fy = frappe.get_doc("Fiscal Year", name)
				self.assertEqual((fy.year_start_date, fy.year_end_date), jalali_year_range(year))
				self.assertFalse(fy.is_short_year)
				self.assertEqual([r.company for r in fy.companies].count(COMPANY), 1)

		# Keep both the ordinary Gregorian length check and the company overlap check.
		bad = frappe.new_doc("Fiscal Year")
		bad.year = "Invalid year"
		bad.year_start_date, bad.year_end_date = "2027-01-01", "2027-12-20"
		self.assertRaises(frappe.exceptions.InvalidDates, bad.insert)
		wrong_end = frappe.new_doc("Fiscal Year")
		wrong_end.year = "1406"
		wrong_end.year_start_date, wrong_end.year_end_date = "2027-03-21", "2028-03-20"
		self.assertRaises(frappe.exceptions.InvalidDates, wrong_end.validate_dates)
		overlap = frappe.new_doc("Fiscal Year")
		overlap.year = "Conflicting year"
		overlap.year_start_date, overlap.year_end_date = "2027-01-01", "2027-12-31"
		overlap.append("companies", {"company": COMPANY})
		self.assertRaises(frappe.NameError, overlap.insert)

	def test_jalali_fiscal_year_rollover(self):
		from unittest.mock import patch

		from erpnext.accounts.doctype.fiscal_year import fiscal_year
		from erpnext.accounts.utils import get_fiscal_year

		from erpnext_iran.overrides import fiscal_year as iran

		frappe.db.savepoint("rollover")
		self.addCleanup(frappe.cache.delete_value, "fiscal_years")
		self.addCleanup(frappe.db.rollback, save_point="rollover")

		def clock(value=None):
			return getdate(value or today)

		# Run both daily jobs twice, including the day a Gregorian year may roll over.
		for today in ("2027-03-17", "2028-03-16", "2028-03-17"):
			with patch.object(fiscal_year, "getdate", clock), patch.object(iran, "getdate", clock):
				for _ in range(2):
					fiscal_year.auto_create_fiscal_year()
					iran.ensure_jalali_fiscal_year()

		fy = frappe.get_doc("Fiscal Year", "1406")
		self.assertEqual((fy.year_start_date, fy.year_end_date), (getdate("2027-03-21"), getdate("2028-03-19")))
		self.assertTrue(fy.auto_created)
		self.assertFalse(fy.is_short_year)
		self.assertEqual([row.company for row in fy.companies], [COMPANY])
		for day, year in (("2028-03-19", "1406"), ("2028-03-20", "1407"), ("2028-03-21", "1407")):
			self.assertEqual(get_fiscal_year(day, company=COMPANY)[0], year)

	def test_jalali_year_setup_preserves_existing_records(self):
		from erpnext_iran.setup.iran_calendar import create_jalali_fiscal_year

		frappe.db.savepoint("existing_years")
		self.addCleanup(frappe.db.rollback, save_point="existing_years")
		shared = create_jalali_fiscal_year(1412)
		create_jalali_fiscal_year(1412, COMPANY)
		self.assertFalse(frappe.get_doc("Fiscal Year", shared).companies)

		# A matching name is insufficient. Do not adopt or rewrite an unrelated year.
		existing = frappe.new_doc("Fiscal Year")
		existing.year = "1414"
		existing.year_start_date, existing.year_end_date = "2032-01-01", "2032-12-31"
		existing.insert()
		self.assertRaises(frappe.ValidationError, create_jalali_fiscal_year, 1414, COMPANY)
		existing.reload()
		self.assertEqual(existing.year_start_date, getdate("2032-01-01"))
		self.assertFalse(existing.companies)

	def test_customer_validation(self):
		customer = frappe.get_doc(
			{
				"doctype": "Customer",
				"customer_name": "علي كريمي",
				"customer_type": "Individual",
				"customer_group": CUSTOMER_GROUP,
				"ir_national_id": "0499370898",
			}
		)
		self.assertRaisesRegex(frappe.ValidationError, "0499370898", customer.insert)
		customer.ir_national_id = "۰۴۹۹۳۷۰۸۹۹"
		customer.insert()
		self.assertEqual(customer.customer_name, "علی کریمی")
		self.assertEqual(customer.ir_national_id, VALID_NATIONAL_CODE)
		self.assertEqual(customer.ir_person_type, "Natural Person")

	def test_bank_account_iban(self):
		if not frappe.db.exists("Bank", "بانک پارسیان"):
			frappe.get_doc({"doctype": "Bank", "bank_name": "بانک پارسیان"}).insert()
		account = frappe.get_doc(
			{
				"doctype": "Bank Account",
				"account_name": "حساب جاری",
				"bank": "بانک پارسیان",
				"iban": "IR82 0540 1026 8002 0817 9090 03",
			}
		)
		self.assertRaisesRegex(frappe.ValidationError, "IBAN", account.insert)
		account.iban = "ir82 0540 1026 8002 0817 9090 02"
		account.insert()
		self.assertEqual(account.iban, VALID_IBAN)

	def test_bank_account_card_validation(self):
		bank = frappe.get_doc({"doctype": "Bank", "bank_name": "IR Card Test Bank"}).insert()
		account = frappe.get_doc(
			{
				"doctype": "Bank Account",
				"account_name": "Card test",
				"bank": bank.name,
				"bank_account_no": "0012345678",
			}
		)
		# No IBAN is required for card validation. Bank account numbers have separate rules.
		invalid = "4111111111111112"
		for value in (invalid, "************1111"):
			account.ir_card_number = value
			with self.assertRaisesRegex(frappe.ValidationError, "card number") as error:
				account.insert()
			self.assertNotIn(value, str(error.exception))
		account.ir_card_number = "۴۱۱۱-١١١١-1111-۱۱۱۱"
		account.insert()
		account.reload()
		self.assertEqual(account.bank_account_no, "0012345678")
		self.assertEqual(account.ir_card_number, "************1111")
		account.branch_code = "012"
		account.save()

		# An unchanged mask may be saved, but a different suffix requires a checked number.
		for value in ("************0002", "4111x111111111111", invalid):
			account.ir_card_number = value
			with self.assertRaisesRegex(frappe.ValidationError, "card number"):
				account.save()
			account.reload()
			self.assertEqual(account.ir_card_number, "************1111")
		account.ir_card_number = "4000 0000 0000 0002"
		account.save()
		account.reload()
		self.assertEqual(account.ir_card_number, "************0002")
		self.assertFalse(frappe.copy_doc(account, ignore_no_copy=False).ir_card_number)
		versions = frappe.get_all(
			"Version", filters={"ref_doctype": "Bank Account", "docname": account.name}, pluck="data"
		)
		for version in versions:
			self.assertNotIn("4000000000000002", version.replace(" ", ""))
		account.ir_card_number = ""
		account.save()
		account.reload()
		self.assertFalse(account.ir_card_number)

	def test_item_stuff_id(self):
		item = frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": "IR-TEST-BAD",
				"item_name": "كالا",
				"item_group": ITEM_GROUP,
				"stock_uom": "Nos",
				"is_stock_item": 0,
				"ir_stuff_id": "123",
			}
		)
		self.assertRaisesRegex(frappe.ValidationError, "13 digits", item.insert)

	def test_sales_invoice_moadian_and_print(self):
		frappe.db.set_value("UOM", "Nos", "ir_moadian_unit_code", "1627")
		if not frappe.db.exists("Item", "IR-TEST-ITEM"):
			frappe.get_doc(
				{
					"doctype": "Item",
					"item_code": "IR-TEST-ITEM",
					"item_name": "کالای آزمایشی",
					"item_group": ITEM_GROUP,
					"stock_uom": "Nos",
					"is_stock_item": 0,
					"ir_stuff_id": "2710000138624",
				}
			).insert()
		customer = frappe.get_doc(
			{
				"doctype": "Customer",
				"customer_name": "مشتری مودیان",
				"customer_type": "Individual",
				"customer_group": CUSTOMER_GROUP,
				"ir_national_id": VALID_NATIONAL_CODE,
			}
		).insert()

		template = frappe.db.get_value("Sales Taxes and Charges Template", {"company": COMPANY}, "name")
		si = frappe.get_doc(
			{
				"doctype": "Sales Invoice",
				"company": COMPANY,
				"customer": customer.name,
				"posting_date": "2026-10-25",
				"set_posting_time": 1,
				"due_date": "2026-11-25",
				"currency": "IRR",
				"conversion_rate": 1,
				"taxes_and_charges": template,
				"items": [{"item_code": "IR-TEST-ITEM", "qty": 2, "rate": 1_500_000}],
			}
		)
		si.extend("taxes", get_taxes_and_charges("Sales Taxes and Charges Template", template))
		si.insert()
		self.assertEqual(si.ir_jalali_posting_date, "1405/08/03")
		self.assertEqual(si.total_taxes_and_charges, 300_000)
		si.submit()
		si.reload()

		self.assertEqual(len(si.ir_tax_id), 22)
		self.assertTrue(si.ir_tax_id.startswith("A1B2C3"))
		self.assertEqual(si.ir_moadian_status, "Pending")

		result = get_moadian_payload(si.name)
		header = result["payload"]["header"]
		self.assertEqual(result["problems"], [], result["problems"])
		self.assertEqual((header["tadis"], header["tvam"], header["tbill"]), (3_000_000, 300_000, 3_300_000))
		self.assertEqual(header["tob"], 1)
		self.assertEqual(header["bid"], VALID_NATIONAL_CODE)
		self.assertEqual(result["payload"]["body"][0]["mu"], "1627")

		html = frappe.get_print("Sales Invoice", si.name, print_format="IR Official Invoice")
		self.assertIn("صورتحساب فروش کالا و خدمات", html)
		self.assertIn(format_jalali(si.posting_date), html)
		self.assertIn("سه میلیون و سیصد هزار ریال", html)
		self.assertIn("3,300,000", html)
		self.assertIn(si.ir_tax_id, html)

	def test_invoice_separates_delivery_from_vat(self):
		from erpnext_iran.moadian.api import get_invoice_lines
		from erpnext_iran.moadian.payload import compute_totals
		from erpnext_iran.setup.taxes import create_vat_templates, vat_output_account

		frappe.db.savepoint("delivery_invoice")
		self.addCleanup(frappe.clear_document_cache, "Company", COMPANY)
		self.addCleanup(frappe.db.rollback, save_point="delivery_invoice")
		ensure_item("IR-DELIVERY-ITEM", "کالای آزمایشی حمل")
		customer = frappe.get_doc(
			{"doctype": "Customer", "customer_name": "مشتری هزینه حمل", "customer_group": CUSTOMER_GROUP}
		).insert()
		template = frappe.db.get_value("Sales Taxes and Charges Template", {"company": COMPANY}, "name")
		si = frappe.get_doc(
			{"doctype": "Sales Invoice", "company": COMPANY, "customer": customer.name, "currency": "IRR",
			 "posting_date": "2026-11-08", "set_posting_time": 1, "due_date": "2026-11-11",
			 "conversion_rate": 1, "taxes_and_charges": template,
			 "items": [{"item_code": "IR-DELIVERY-ITEM", "qty": 1, "rate": 1_000_000}]}
		)  # fmt: skip
		si.extend("taxes", get_taxes_and_charges("Sales Taxes and Charges Template", template))
		si.append(
			"taxes",
			{
				"charge_type": "On Net Total",
				"account_head": get_account(COMPANY, "4204"),
				"description": "Delivery",
				"rate": 2,
			},
		)
		si.insert()
		si.submit()
		si.reload()
		self.assertEqual(si.base_total_taxes_and_charges, 120_000)
		self.assertEqual(si.base_grand_total, 1_120_000)
		lines = get_invoice_lines(si)
		self.assertEqual((lines[0]["vat_rate"], lines[0]["vat_amount"]), (10, 100_000))
		self.assertEqual(lines[0]["other_charges"], 20_000)
		self.assertEqual(compute_totals(lines)["total"], si.base_grand_total)
		html = frappe.get_print("Sales Invoice", si.name, print_format="IR Official Invoice")
		self.assertIn("سایر هزینه‌ها", html)
		for amount in ("100,000", "20,000", "1,120,000"):
			self.assertIn(f">{amount}<", html)
		self.assertNotIn(">120,000<", html)
		with self.assertRaisesRegex(frappe.ValidationError, "non-VAT"):
			get_moadian_payload(si.name)

		# A change to the company's default must not reclassify a posted invoice.
		self.assertEqual(si.ir_vat_output_account, get_account(COMPANY, "210201"))
		custom = get_account(COMPANY, "210203")
		create_vat_templates(COMPANY, 8, output_account=custom)
		self.assertEqual(vat_output_account(COMPANY), custom)
		si.reload()
		self.assertEqual(get_invoice_lines(si)[0]["vat_amount"], 100_000)

	def test_vat_return(self):
		from erpnext_iran.erpnext_iran.report.ir_vat_return import ir_vat_return

		filters = {"company": COMPANY, "jalali_year": 1405, "season": "Autumn"}

		def summary():
			rows = ir_vat_return.execute(filters)[1]
			return {r["description"]: (r["base_amount"] or 0, r["vat_amount"] or 0) for r in rows}

		before = summary()
		ensure_item("IR-VAT-ITEM", "کالای مشمول")
		exempt_template = frappe.db.get_value("Item Tax Template", {"company": COMPANY}, "name")
		ensure_item("IR-EXEMPT-ITEM", "کالای معاف", [{"item_tax_template": exempt_template}])
		customer = frappe.get_doc(
			{"doctype": "Customer", "customer_name": "مشتری ارزش افزوده", "customer_group": CUSTOMER_GROUP,
			 "ir_economic_code": "411111111111"}
		).insert()  # fmt: skip
		if not frappe.db.exists("Supplier Group", "IR Test Suppliers"):
			frappe.get_doc(
				{"doctype": "Supplier Group", "supplier_group_name": "IR Test Suppliers",
				 "parent_supplier_group": "All Supplier Groups"}
			).insert()  # fmt: skip
		supplier = frappe.get_doc(
			{"doctype": "Supplier", "supplier_name": "تامین کننده ارزش افزوده", "supplier_group": "IR Test Suppliers"}
		).insert()

		# Aban 1405: 2,000,000 taxable + 500,000 exempt sold, 1,000,000 taxable bought
		sales_template = frappe.db.get_value("Sales Taxes and Charges Template", {"company": COMPANY}, "name")
		si = frappe.get_doc(
			{
				"doctype": "Sales Invoice",
				"company": COMPANY,
				"customer": customer.name,
				"posting_date": "2026-11-01",
				"set_posting_time": 1,
				"due_date": "2026-11-30",
				"currency": "IRR",  # a fresh site's price lists are in USD
				"conversion_rate": 1,
				"taxes_and_charges": sales_template,
				"items": [
					{"item_code": "IR-VAT-ITEM", "qty": 1, "rate": 2_000_000},
					{"item_code": "IR-EXEMPT-ITEM", "qty": 1, "rate": 500_000},
				],
			}
		)  # fmt: skip
		si.extend("taxes", get_taxes_and_charges("Sales Taxes and Charges Template", sales_template))
		si.insert()
		self.assertEqual(si.total_taxes_and_charges, 200_000)
		si.submit()

		# Print and Moadian must agree with the posted VAT even when only one line is taxable.
		invoice = get_moadian_payload(si.name)["payload"]
		self.assertEqual([(row["vra"], row["vam"]) for row in invoice["body"]], [(10, 200_000), (0, 0)])
		self.assertEqual(invoice["header"]["tvam"], si.base_total_taxes_and_charges)
		self.assertEqual(invoice["header"]["tbill"], si.base_grand_total)
		html = frappe.get_print("Sales Invoice", si.name, print_format="IR Official Invoice")
		self.assertIn("2,700,000", html)
		self.assertNotIn("2,750,000", html)

		purchase_template = frappe.db.get_value("Purchase Taxes and Charges Template", {"company": COMPANY}, "name")
		pi = frappe.get_doc(
			{
				"doctype": "Purchase Invoice",
				"company": COMPANY,
				"supplier": supplier.name,
				"posting_date": "2026-11-02",
				"set_posting_time": 1,
				"due_date": "2026-11-30",
				"currency": "IRR",
				"conversion_rate": 1,
				"taxes_and_charges": purchase_template,
				"items": [{"item_code": "IR-VAT-ITEM", "qty": 1, "rate": 1_000_000}],
			}
		)
		pi.extend("taxes", get_taxes_and_charges("Purchase Taxes and Charges Template", purchase_template))
		pi.insert()
		pi.submit()

		# an invoice to a customer abroad is an export sale
		abroad = frappe.get_doc(
			{"doctype": "Customer", "customer_name": "Hamburg Trading GmbH", "customer_group": CUSTOMER_GROUP}
		).insert()
		address = frappe.get_doc(
			{
				"doctype": "Address",
				"address_title": abroad.name,
				"address_type": "Billing",
				"address_line1": "Hafenstrasse 1",
				"city": "Hamburg",
				"country": "Germany",
				"links": [{"link_doctype": "Customer", "link_name": abroad.name}],
			}
		).insert()
		export = frappe.get_doc(
			{
				"doctype": "Sales Invoice",
				"company": COMPANY,
				"customer": abroad.name,
				"customer_address": address.name,
				"posting_date": "2026-11-03",
				"set_posting_time": 1,
				"due_date": "2026-11-30",
				"currency": "IRR",
				"conversion_rate": 1,
				"items": [{"item_code": "IR-VAT-ITEM", "qty": 2, "rate": 2_000_000}],
			}
		).insert()
		self.assertEqual(export.ir_is_export, 1)
		export.submit()

		after = summary()

		def delta(label):
			return tuple(round(a - b, 2) for a, b in zip(after[label], before.get(label, (0, 0))))

		self.assertEqual(delta(_("Taxable Sales")), (2_000_000, 200_000))
		self.assertEqual(delta(_("Exempt Sales")), (500_000, 0))
		self.assertEqual(delta(_("Export Sales (Zero-Rated)")), (4_000_000, 0))
		self.assertEqual(delta(_("Taxable Purchases")), (1_000_000, 100_000))
		# invoices and the ledger agree
		self.assertEqual(after[_("Difference From Invoices")][1], 0)

		# by party: the customer's economic code is listed
		columns, rows = ir_vat_return.execute(dict(filters, view="Sales by Party"))[:2]
		row = next(r for r in rows if r["party"] == customer.name)
		self.assertEqual((row["taxable"], row["exempt"], row["vat"]), (2_000_000, 500_000, 200_000))
		self.assertEqual(row["ir_economic_code"], "411111111111")
		self.assertEqual(row["grand_total"], 2_700_000)
		row = next(r for r in rows if r["party"] == abroad.name)
		self.assertEqual((row["taxable"], row["exempt"], row["export"]), (0, 0, 4_000_000))

		# a season without these invoices
		spring = ir_vat_return.execute(dict(filters, season="Spring", view="Purchases by Party"))[1]
		self.assertFalse([r for r in spring if r["party"] == supplier.name])


	def test_legal_books(self):
		from erpnext_iran.books import api
		from erpnext_iran.books.data import get_journal, get_ledger

		cash, bank, sales = (get_account(COMPANY, n) for n in ("110101", "110103", "4101"))
		general_cash = frappe.db.get_value("Account", cash, "parent_account")  # 1101
		filters = frappe._dict(company=COMPANY, jalali_year=1405, period="9", level="General")  # Azar

		opening = get_ledger(filters)[0].get(general_cash, {}).get("balance", 0)
		vouchers_before = {r["voucher_number"] for r in get_journal(dict(filters, period="Whole Year"))[0]
						   if str(r["posting_date"]) < "2026-11-22"}  # fmt: skip

		def journal_entry(date, debit_account, amount, remark):
			je = frappe.get_doc(
				{
					"doctype": "Journal Entry",
					"company": COMPANY,
					"posting_date": date,
					"user_remark": remark,
					"accounts": [
						{"account": debit_account, "debit_in_account_currency": amount},
						{"account": sales, "credit_in_account_currency": amount},
					],
				}
			).insert()
			je.submit()
			return je

		first = journal_entry("2026-11-25", cash, 1_000_000, "فروش نقدی")  # 4 Azar 1405
		second = journal_entry("2026-12-01", bank, 500_000, "فروش بانکی")  # 10 Azar 1405
		transfer = frappe.get_doc(
			{"doctype": "Journal Entry", "company": COMPANY, "posting_date": "2026-12-02", "accounts": [
				{"account": bank, "debit_in_account_currency": 200_000},
				{"account": cash, "credit_in_account_currency": 200_000}]}
		).insert()  # fmt: skip
		transfer.submit()

		rows = get_journal(filters)[0]
		mine = [r for r in rows if r["voucher_no"] in (first.name, second.name, transfer.name)]
		# cash to bank inside general account 1101 nets to nothing at the general level
		self.assertEqual({r["voucher_no"] for r in mine}, {first.name, second.name})
		self.assertEqual([(r["first"], r["debit"], r["credit"]) for r in mine],
						 [(True, 1_000_000, 0), (False, 0, 1_000_000), (True, 500_000, 0), (False, 0, 500_000)])  # fmt: skip
		self.assertEqual(mine[0]["jalali_date"], "1405/09/04")
		self.assertEqual(mine[0]["account_number"], "1101")
		self.assertIn("فروش نقدی", mine[0]["description"])
		# numbering continues the fiscal year's
		self.assertGreater(mine[0]["voucher_number"], max(vouchers_before, default=0))
		self.assertEqual(mine[2]["voucher_number"], mine[0]["voucher_number"] + 1)
		self.assertEqual(sum(r["debit"] for r in rows), sum(r["credit"] for r in rows))

		# subsidiary level shows the transfer
		subsidiary = get_journal(dict(filters, level="Subsidiary"))[0]
		self.assertIn(transfer.name, {r["voucher_no"] for r in subsidiary})

		ledger = get_ledger(filters)[0]
		self.assertAlmostEqual(ledger[general_cash]["balance"], opening + 1_500_000)
		bank_ledger = get_ledger(dict(filters, level="Subsidiary", account=bank))[0]
		self.assertEqual(list(bank_ledger), [bank])
		mine = [r["debit"] for r in bank_ledger[bank]["rows"] if r.get("voucher_no") in (second.name, transfer.name)]
		self.assertEqual(mine, [500_000, 200_000])

		# PDF pages carry their totals forward (rendered in Persian, as for a Persian user)
		lang, frappe.local.lang = frappe.local.lang, "fa"
		self.addCleanup(setattr, frappe.local, "lang", lang)
		api.ROWS_PER_PAGE = 2
		try:
			html = api.render_book("journal", filters)
		finally:
			api.ROWS_PER_PAGE = 30
		self.assertIn("دفتر روزنامه", html)
		self.assertIn("جمع نقل به صفحه بعد", html)
		self.assertIn("جمع نقل از صفحه قبل", html)
		html = api.render_book("ledger", filters)
		self.assertIn("دفتر کل", html)
		self.assertIn("جمع و مانده", html)
		api.download_pdf("ledger", frappe.as_json(filters))
		self.assertTrue(frappe.local.response.filecontent.startswith(b"%PDF"))

	def test_sayad_id_per_company(self):
		other = frappe.get_doc(
			{
				"doctype": "Company",
				"company_name": "IR Cheque Test Company",
				"abbr": "IRCT",
				"country": iran_country(),
				"default_currency": "IRR",
			}
		).insert()
		customer = frappe.get_doc(
			{"doctype": "Customer", "customer_name": "IR Cheque Customer", "customer_group": CUSTOMER_GROUP}
		).insert()

		def draft(company, sayad_id):
			return frappe.get_doc(
				{
					"doctype": "IR Cheque",
					"cheque_type": "Received",
					"company": company,
					"party_type": "Customer",
					"party": customer.name,
					"sayad_id": sayad_id,
					"amount": 1_000,
					"due_date": "2026-12-15",
				}
			).insert()

		first = draft(COMPANY, "0000111122223333")
		first.save()
		other_draft = draft(other.name, "۰۰۰۰-۱۱۱۱-۲۲۲۲-۳۳۳۳")
		self.assertEqual(other_draft.sayad_id, first.sayad_id)
		for doc in (first, other_draft):
			with self.subTest(company=doc.company), self.assertRaisesRegex(frappe.ValidationError, doc.name):
				draft(doc.company, "٠٠٠٠ ١١١١ ٢٢٢٢ ٣٣٣٣")
		changed = draft(COMPANY, "0000111122223334")
		changed.sayad_id = first.sayad_id
		with self.assertRaisesRegex(frappe.ValidationError, first.name):
			changed.save()

	def make_cheque_supplier(self, name):
		if not frappe.db.exists("Supplier Group", "IR Test Suppliers"):
			frappe.get_doc(
				{"doctype": "Supplier Group", "supplier_group_name": "IR Test Suppliers",
				 "parent_supplier_group": "All Supplier Groups"}
			).insert()  # fmt: skip
		return frappe.get_doc(
			{"doctype": "Supplier", "supplier_name": name, "supplier_group": "IR Test Suppliers"}
		).insert()

	def cheque_book_fixture(self, first_serial):
		supplier = self.make_cheque_supplier(f"IR Test Supplier {first_serial}")
		book = frappe.get_doc(
			{
				"doctype": "IR Cheque Book",
				"company": COMPANY,
				"bank_account": get_account(COMPANY, "110103"),
				"first_serial": first_serial,
				"leaves": 25,
			}
		).insert()

		def draft(serial, **extra):
			return frappe.get_doc(
				{
					"doctype": "IR Cheque",
					"cheque_type": "Issued",
					"company": COMPANY,
					"party_type": "Supplier",
					"party": supplier.name,
					"cheque_book": book.name,
					"serial": str(serial),
					"sayad_id": f"{serial:016d}",
					"amount": 1_000_000,
					"issue_date": "2026-11-01",
					"due_date": "2026-12-15",
					**extra,
				}
			).insert()

		return book, draft

	def test_cheque_book_bank_account(self):
		from erpnext_iran.erpnext_iran.doctype.ir_cheque.ir_cheque import make_movement

		book, draft = self.cheque_book_fixture(2000)
		bank = book.bank_account
		other = frappe.get_doc(
			{
				"doctype": "Account",
				"company": COMPANY,
				"account_name": "Second Test Bank",
				"parent_account": frappe.db.get_value("Account", bank, "parent_account"),
				"account_type": "Bank",
			}
		).insert().name
		with self.assertRaisesRegex(frappe.ValidationError, book.name):
			draft(2000, bank_account=other)
		issued = draft(2001)
		self.assertEqual(issued.bank_account, bank)
		issued.submit()
		issued.reload()
		issued.bank_account = other
		with self.assertRaisesRegex(frappe.ValidationError, book.name):
			issued.save()
		book.reload()
		book.bank_account = other
		with self.assertRaisesRegex(frappe.ValidationError, issued.name):
			book.save()

		# Reject the override before creating a Journal Entry, even via the API.
		entries = frappe.db.count("Journal Entry", {"company": COMPANY})
		with self.assertRaisesRegex(frappe.ValidationError, book.name):
			make_movement(issued.name, "clear", "2026-12-15", bank_account=other)
		issued.reload()
		self.assertEqual((issued.bank_account, issued.status, len(issued.movements)), (bank, "Issued", 1))
		# A mismatched bank saved by an older release must not be used implicitly either.
		frappe.db.set_value("IR Cheque", issued.name, "bank_account", other)
		with self.assertRaisesRegex(frappe.ValidationError, book.name):
			make_movement(issued.name, "clear", "2026-12-15")
		self.assertEqual(frappe.db.count("Journal Entry", {"company": COMPANY}), entries)
		result = make_movement(issued.name, "clear", "2026-12-15", bank_account=bank)
		credits = frappe.get_all(
			"GL Entry",
			filters={"voucher_no": result["journal_entry"], "credit": [">", 0], "is_cancelled": 0},
			fields=["account", "credit"],
		)
		self.assertEqual([(row.account, row.credit) for row in credits], [(bank, 1_000_000)])
		self.assertEqual(frappe.db.get_value("IR Cheque", issued.name, "bank_account"), bank)
		# Bouncing reverses the liability without drawing on either bank.
		bounced = draft(2002)
		bounced.submit()
		make_movement(bounced.name, "bounce", "2026-12-15", bank_account=other)
		bounced.reload()
		self.assertEqual((bounced.status, bounced.bank_account), ("Bounced", bank))

	def test_disabled_cheque_book(self):
		from erpnext_iran.erpnext_iran.doctype.ir_cheque.ir_cheque import make_movement

		book, draft = self.cheque_book_fixture(3000)
		pending, issued, bounced = draft(3000), draft(3001), draft(3002)
		issued.submit()
		bounced.submit()
		book.reload()
		book.disabled = 1
		book.save()
		entries = frappe.db.count("Journal Entry", {"company": COMPANY})
		with self.assertRaisesRegex(frappe.ValidationError, book.name):
			draft(3003)
		with self.assertRaisesRegex(frappe.ValidationError, book.name):
			pending.save()
		pending.reload()
		with self.assertRaisesRegex(frappe.ValidationError, book.name):
			pending.submit()
		self.assertEqual(frappe.db.get_value("IR Cheque", pending.name, "docstatus"), 0)
		self.assertEqual(frappe.db.count("Journal Entry", {"company": COMPANY}), entries)
		self.assertEqual(make_movement(issued.name, "clear", "2026-12-15")["status"], "Cleared")
		self.assertEqual(make_movement(bounced.name, "bounce", "2026-12-15")["status"], "Bounced")
		issued.reload()
		issued.cancel()
		self.assertEqual(frappe.db.get_value("IR Cheque Book", book.name, "used_leaves"), 1)
		book.reload()
		book.disabled = 0
		book.save()
		pending.reload()
		pending.submit()
		self.assertEqual(pending.status, "Issued")

	def test_cheques(self):
		from erpnext.accounts.utils import get_balance_on

		from erpnext_iran.erpnext_iran.doctype.ir_cheque.ir_cheque import get_actions, make_movement
		from erpnext_iran.erpnext_iran.report.ir_cheque_register import ir_cheque_register

		notes_receivable, in_collection, notes_payable, bank = (
			get_account(COMPANY, n) for n in ("110302", "110303", "210102", "110103")
		)
		customer = frappe.get_doc(
			{"doctype": "Customer", "customer_name": "مشتری چک", "customer_group": CUSTOMER_GROUP}
		).insert()
		supplier = self.make_cheque_supplier("تامین کننده چک")

		def balances():
			return {
				"notes_receivable": get_balance_on(notes_receivable, "2027-03-20"),
				"in_collection": get_balance_on(in_collection, "2027-03-20"),
				"notes_payable": get_balance_on(notes_payable, "2027-03-20"),
				"bank": get_balance_on(bank, "2027-03-20"),
				"customer": get_balance_on(party_type="Customer", party=customer.name, company=COMPANY, date="2027-03-20"),
				"supplier": get_balance_on(party_type="Supplier", party=supplier.name, company=COMPANY, date="2027-03-20"),
			}

		def changes(before):
			after = balances()
			return {key: round(after[key] - before[key]) for key in after if round(after[key] - before[key])}

		def cheque(cheque_type, sayad_id, amount, **extra):
			doc = frappe.get_doc(
				{
					"doctype": "IR Cheque",
					"cheque_type": cheque_type,
					"company": COMPANY,
					"party_type": "Customer" if cheque_type == "Received" else "Supplier",
					"party": customer.name if cheque_type == "Received" else supplier.name,
					"sayad_id": sayad_id,
					"amount": amount,
					"issue_date": "2026-10-25",
					"due_date": "2026-12-15",
					**extra,
				}
			)
			return doc.insert()

		def assert_replay_rejected(doc, action):
			doc.reload()
			status = doc.status
			entries = [m.journal_entry for m in doc.movements]
			filters = {"company": COMPANY, "cheque_no": doc.serial or doc.sayad_id}
			count = frappe.db.count("Journal Entry", filters)
			self.assertRaises(frappe.ValidationError, make_movement, doc.name, action, "2026-12-16")
			doc.reload()
			self.assertEqual(doc.status, status)
			self.assertEqual([m.journal_entry for m in doc.movements], entries)
			self.assertEqual(frappe.db.count("Journal Entry", filters), count)

		# received cheque: register, deposit, clear
		before = balances()
		received = cheque("Received", "۱۱۱۱۲۲۲۲۳۳۳۳۴۴۴۴", 5_000_000, serial="۱۲۳۴۵")
		self.assertEqual(received.sayad_id, "1111222233334444")
		self.assertEqual(received.notes_account, notes_receivable)
		received.submit()
		self.assertEqual(received.status, "Received")
		assert_replay_rejected(received, "submit")
		self.assertEqual(changes(before), {"notes_receivable": 5_000_000, "customer": -5_000_000})
		self.assertEqual(get_actions(received.name), ["deposit", "clear", "bounce", "endorse"])

		make_movement(received.name, "deposit", "2026-12-14", bank_account=bank)
		assert_replay_rejected(received, "deposit")
		self.assertEqual(changes(before), {"in_collection": 5_000_000, "customer": -5_000_000})
		result = make_movement(received.name, "clear", "2026-12-16")
		self.assertEqual(result["status"], "Cleared")
		assert_replay_rejected(received, "submit")
		assert_replay_rejected(received, "clear")
		self.assertEqual(changes(before), {"bank": 5_000_000, "customer": -5_000_000})
		received.reload()
		self.assertEqual([m.to_status for m in received.movements], ["Received", "Deposited", "Cleared"])
		self.assertEqual(get_actions(received.name), [])
		self.assertRaises(frappe.ValidationError, make_movement, received.name, "bounce")

		# same Sayad ID twice, or a malformed one
		self.assertRaises(frappe.ValidationError, cheque, "Received", "1111222233334444", 1_000)
		with self.assertRaisesRegex(frappe.ValidationError, received.name):
			cheque("Issued", "1111-2222-3333-4444", 1_000)
		self.assertRaises(frappe.ValidationError, cheque, "Received", "12345", 1_000)

		# endorsed to the supplier, then handed back bounced
		before = balances()
		endorsed = cheque("Received", "5555666677778888", 2_000_000)
		endorsed.submit()
		self.assertRaises(frappe.ValidationError, make_movement, endorsed.name, "endorse")  # no supplier
		make_movement(endorsed.name, "endorse", "2026-11-01", endorsee=supplier.name)
		with self.assertRaisesRegex(frappe.ValidationError, endorsed.name):
			cheque("Issued", endorsed.sayad_id, 2_000_000)
		self.assertEqual(changes(before), {"customer": -2_000_000, "supplier": 2_000_000})
		make_movement(endorsed.name, "bounce", "2026-12-20")
		self.assertEqual(changes(before), {})  # the customer owes again, so do we
		self.assertEqual(frappe.db.get_value("IR Cheque", endorsed.name, "status"), "Bounced")

		# issued cheque from a cheque book
		book = frappe.get_doc(
			{"doctype": "IR Cheque Book", "company": COMPANY, "bank_account": bank, "series": "۱۲/ب",
			 "first_serial": 1000, "leaves": 25}
		).insert()  # fmt: skip
		self.assertRaises(frappe.ValidationError, cheque, "Issued", "9999000011112222", 1_000,
						  cheque_book=book.name, serial="1025")  # fmt: skip
		with self.assertRaises(frappe.ValidationError):
			cheque("Received", "9999000011112222", 1_000, cheque_book=book.name, serial="1001")
		before = balances()
		issued = cheque("Issued", "9999000011112222", 3_000_000, cheque_book=book.name, serial="1001")
		self.assertEqual((issued.bank_account, issued.notes_account), (bank, notes_payable))
		with self.assertRaisesRegex(frappe.ValidationError, issued.name):
			cheque("Received", "۹۹۹۹۰۰۰۰۱۱۱۱۲۲۲۲", 1_000)
		# Drafts reserve a leaf too, regardless of leading zeros or digit script.
		with self.assertRaisesRegex(frappe.ValidationError, issued.name):
			cheque("Issued", "9999000011113333", 1_000, cheque_book=book.name, serial="01001")
		issued.submit()
		assert_replay_rejected(issued, "submit")
		self.assertEqual(frappe.db.get_value("IR Cheque Book", book.name, "used_leaves"), 1)
		for serial in ("1001", "01001", "۱۰۰۱", "١٠٠١", "۰۰1٠0۱"):
			with self.subTest(serial=serial), self.assertRaisesRegex(frappe.ValidationError, issued.name):
				cheque("Issued", "9999000011113333", 1_000, cheque_book=book.name, serial=serial)
		cheque("Issued", "9999000011113333", 1_000, cheque_book=book.name, serial="1002")
		other_book = frappe.copy_doc(book).insert()
		cheque("Issued", "9999000011114444", 1_000, cheque_book=other_book.name, serial="1001")
		self.assertEqual(changes(before), {"notes_payable": -3_000_000, "supplier": 3_000_000})
		make_movement(issued.name, "clear", "2026-12-15")
		self.assertEqual(changes(before), {"bank": -3_000_000, "supplier": 3_000_000})

		# the register lists open cheques by due date
		pending = cheque("Received", "1212343456567878", 700_000)
		pending.submit()
		rows = ir_cheque_register.execute({"company": COMPANY, "status": "Open"})[1]
		self.assertIn(pending.name, [r.name for r in rows])
		self.assertNotIn(received.name, [r.name for r in rows])

		# cancelling undoes every step
		before = balances()
		entries = [m.journal_entry for m in frappe.get_doc("IR Cheque", issued.name).movements]
		frappe.get_doc("IR Cheque", issued.name).cancel()
		self.assertEqual(changes(before), {"bank": 3_000_000, "supplier": -3_000_000})
		self.assertEqual({frappe.db.get_value("Journal Entry", je, "docstatus") for je in entries}, {2})
		self.assertEqual(frappe.db.get_value("IR Cheque", issued.name, "status"), "Cancelled")
		self.assertEqual(frappe.db.get_value("IR Cheque Book", book.name, "used_leaves"), 0)
		reused = cheque("Received", issued.sayad_id, 1_000)
		with self.assertRaisesRegex(frappe.ValidationError, reused.name):
			cheque("Issued", issued.sayad_id, 1_000)

		# A cancelled cheque frees its leaf. Keep the printed serial on the replacement.
		replacement = cheque("Issued", "9999000011115555", 1_000, cheque_book=book.name, serial="۰۰۱۰۰۱")
		replacement.submit()
		replacement.reload()
		self.assertEqual(replacement.serial, "۰۰۱۰۰۱")
		entry = replacement.movements[0].journal_entry
		self.assertEqual(frappe.db.get_value("Journal Entry", entry, "cheque_no"), replacement.serial)
		with self.assertRaisesRegex(frappe.ValidationError, replacement.name):
			cheque("Issued", "9999000011116666", 1_000, cheque_book=book.name, serial="1001")

	def moadian_env(self):
		"""(mock server, key path, invoice(rate) -> submitted invoice name, status(name)) with the
		settings pointing at a fresh taxpayer key; restored after the test."""
		import tempfile

		from erpnext_iran.tests.moadian_mock import MockMoadianServer

		server = MockMoadianServer("A1B2C3")
		key_path, cert_path = server.install_keys(tempfile.mkdtemp())
		settings = frappe.get_doc("Iran Localization Settings")
		saved = {f: settings.get(f) for f in ("moadian_private_key_path", "moadian_certificate_path", "moadian_auto_send")}
		settings.update({"moadian_private_key_path": key_path, "moadian_certificate_path": cert_path})
		settings.save()

		def restore():
			doc = frappe.get_doc("Iran Localization Settings")
			doc.update(saved)
			doc.save()

		self.addCleanup(restore)

		def invoice(rate):
			customer = frappe.db.get_value("Customer", {"customer_name": "مشتری مودیان"}) or frappe.get_doc(
				{"doctype": "Customer", "customer_name": "مشتری مودیان", "customer_group": CUSTOMER_GROUP,
				 "customer_type": "Individual", "ir_national_id": VALID_NATIONAL_CODE}
			).insert().name  # fmt: skip
			template = frappe.db.get_value("Sales Taxes and Charges Template", {"company": COMPANY}, "name")
			si = frappe.get_doc(
				{
					"doctype": "Sales Invoice",
					"company": COMPANY,
					"customer": customer,
					"posting_date": "2026-11-10",
					"set_posting_time": 1,
					"due_date": "2026-12-10",
					"currency": "IRR",
					"conversion_rate": 1,
					"taxes_and_charges": template,
					"items": [{"item_code": "IR-MOADIAN-ITEM", "qty": 1, "rate": rate}],
				}
			)
			si.extend("taxes", get_taxes_and_charges("Sales Taxes and Charges Template", template))
			si.insert()
			si.submit()
			return si.name

		status = lambda name: frappe.db.get_value(  # noqa: E731
			"Sales Invoice",
			name,
			["ir_moadian_status", "ir_moadian_reference", "ir_moadian_error", "ir_tax_id", "ir_invoice_subject",
			 "ir_reference_tax_id", "ir_cancel_tax_id", "ir_cancel_reference"],
			as_dict=True,
		)  # fmt: skip
		frappe.db.set_value("UOM", "Nos", "ir_moadian_unit_code", "1627")
		if not frappe.db.exists("Item", "IR-MOADIAN-ITEM"):
			frappe.get_doc(
				{"doctype": "Item", "item_code": "IR-MOADIAN-ITEM", "item_name": "کالای مودیان", "item_group": ITEM_GROUP,
				 "stock_uom": "Nos", "is_stock_item": 0, "ir_stuff_id": "2710000138624"}
			).insert()  # fmt: skip

		return server, key_path, invoice, status

	def test_moadian_sending(self):
		from unittest.mock import patch

		from erpnext_iran.moadian import sender
		from erpnext_iran.tests.moadian_mock import MockMoadianServer

		server, key_path, invoice, status = self.moadian_env()

		# accepted: sent with the tax ID, checked, accepted
		accepted = invoice(1_000_000)
		self.assertEqual(status(accepted).ir_moadian_status, "Pending")
		self.assertEqual(sender.send_invoices([accepted], session=server), {accepted: "Sent"}, status(accepted).ir_moadian_error)
		sent = status(accepted)
		self.assertTrue(sent.ir_moadian_reference)
		received = server.invoices[sent.ir_moadian_reference]["invoice"]
		self.assertEqual(received["header"]["taxid"], sent.ir_tax_id)  # decrypted and verified by the server
		self.assertEqual(sender.check_status([accepted], session=server), {accepted: "Accepted"})

		# rejected with the organization's message, then sent again once fixed
		rejected = invoice(2_000_000)
		reject = [{"code": "0200", "message": "کد کالا نامعتبر است", "errorType": "ERROR"}]
		with patch.object(MockMoadianServer, "check_invoice", staticmethod(lambda inv: reject)):
			sender.send_invoices([rejected], session=server)
		sender.check_status([rejected], session=server)
		self.assertEqual(status(rejected).ir_moadian_status, "Rejected")
		self.assertIn("کد کالا نامعتبر است", status(rejected).ir_moadian_error)
		sender.send_invoices([rejected], session=server)
		sender.check_status([rejected], session=server)
		self.assertEqual(status(rejected).ir_moadian_status, "Accepted")
		self.assertEqual(status(rejected).ir_moadian_error, "")

		# no key file: stays Pending with the reason
		missing = invoice(3_000_000)
		frappe.db.set_single_value("Iran Localization Settings", "moadian_private_key_path", "/nonexistent/key.pem")
		frappe.clear_document_cache("Iran Localization Settings", "Iran Localization Settings")
		sender.send_invoices([missing], session=server)
		self.assertEqual(status(missing).ir_moadian_status, "Pending")
		self.assertIn("/nonexistent/key.pem", status(missing).ir_moadian_error)
		frappe.db.set_single_value("Iran Localization Settings", "moadian_private_key_path", key_path)
		frappe.clear_document_cache("Iran Localization Settings", "Iran Localization Settings")

		# the 5-minute job sends and checks only when automatic sending is on
		original = sender.get_client
		with patch.object(sender, "get_client", lambda company, session=None: original(company, server)):
			sender.process_queue()
			self.assertEqual(status(missing).ir_moadian_status, "Pending")
			frappe.db.set_single_value("Iran Localization Settings", "moadian_auto_send", 1)
			frappe.clear_document_cache("Iran Localization Settings", "Iran Localization Settings")
			sender.process_queue()  # sends
			sender.process_queue()  # checks
		self.assertEqual(status(missing).ir_moadian_status, "Accepted")

	def test_moadian_incomplete_item_taxes_do_not_block_other_invoices(self):
		from erpnext_iran.moadian import sender

		server, _key, invoice, status = self.moadian_env()
		broken, valid = invoice(1_000_000), invoice(2_000_000)
		filters = {"parenttype": "Sales Invoice", "parent": broken}
		if frappe.get_meta("Sales Invoice").has_field("item_wise_tax_details"):
			frappe.db.delete("Item Wise Tax Detail", filters)
		else:
			frappe.db.set_value("Sales Taxes and Charges", filters, "item_wise_tax_detail", None)
		self.assertRaises(frappe.ValidationError, get_moadian_payload, broken)
		self.assertEqual(sender.send_invoices([broken, valid], session=server), {broken: "Pending", valid: "Sent"})
		self.assertIn("Not sent", status(broken).ir_moadian_error)
		self.assertEqual(len(server.invoices), 1)

	def test_moadian_cancel_correct_return(self):
		from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

		from erpnext_iran.moadian import sender

		server, _key, invoice, status = self.moadian_env()

		def accept(name):
			sender.send_invoices([name], session=server)
			sender.check_status([name], session=server)
			self.assertEqual(status(name).ir_moadian_status, "Accepted")

		def received(reference):
			return server.invoices[reference]["invoice"]["header"]

		# return of an accepted invoice: subject 4, refers to the original's tax ID
		original = invoice(1_000_000)
		accept(original)
		credit_note = make_sales_return(original)
		credit_note.posting_date = "2026-11-11"  # after its invoice
		credit_note.insert()
		credit_note.submit()
		note = status(credit_note.name)
		self.assertEqual((note.ir_invoice_subject, note.ir_reference_tax_id), ("4", status(original).ir_tax_id))
		accept(credit_note.name)
		header = received(status(credit_note.name).ir_moadian_reference)
		self.assertEqual((header["ins"], header["irtaxid"]), (4, status(original).ir_tax_id))

		# a return waits until its invoice is accepted
		unsent = invoice(1_500_000)
		early = make_sales_return(unsent)
		early.posting_date = "2026-11-11"
		early.insert()
		early.submit()
		sender.send_invoices([early.name], session=server)
		self.assertEqual(status(early.name).ir_moadian_status, "Pending")
		self.assertIn(status(unsent).ir_tax_id, status(early.name).ir_moadian_error)

		# not cancellable while Moadian's answer is outstanding
		in_flight = invoice(2_000_000)
		sender.send_invoices([in_flight], session=server)
		self.assertRaises(frappe.ValidationError, frappe.get_doc("Sales Invoice", in_flight).cancel)

		# cancelling an accepted invoice sends a cancellation (subject 3) with its own tax ID
		cancelled = invoice(2_500_000)
		accept(cancelled)
		frappe.get_doc("Sales Invoice", cancelled).cancel()
		pending = status(cancelled)
		self.assertEqual(pending.ir_moadian_status, "Cancellation Pending")
		self.assertEqual(len(pending.ir_cancel_tax_id), 22)
		self.assertNotEqual(pending.ir_cancel_tax_id, pending.ir_tax_id)
		self.assertEqual(sender.send_invoices([cancelled], session=server), {cancelled: "Cancellation Sent"})
		header = received(status(cancelled).ir_cancel_reference)
		self.assertEqual((header["ins"], header["taxid"], header["irtaxid"]), (3, pending.ir_cancel_tax_id, pending.ir_tax_id))
		self.assertEqual(sender.check_status([cancelled], session=server), {cancelled: "Cancelled"})

		# cancelled then amended before the cancellation went out: a correction (subject 2) instead
		corrected = invoice(3_000_000)
		accept(corrected)
		old = frappe.get_doc("Sales Invoice", corrected)
		old.cancel()
		amendment = frappe.copy_doc(old)  # what the form's Amend button does
		amendment.docstatus = 0
		amendment.amended_from = old.name
		amendment.items[0].rate = 3_300_000
		amendment.insert()
		amendment.submit()
		new = status(amendment.name)
		self.assertEqual((new.ir_invoice_subject, new.ir_reference_tax_id), ("2", old.ir_tax_id))
		self.assertEqual(status(corrected).ir_moadian_status, "Corrected")
		accept(amendment.name)
		header = received(status(amendment.name).ir_moadian_reference)
		self.assertEqual((header["ins"], header["irtaxid"], header["tadis"]), (2, old.ir_tax_id, 3_300_000))

		# never accepted: nothing to cancel in Moadian
		never = invoice(3_500_000)
		frappe.get_doc("Sales Invoice", never).cancel()
		self.assertEqual(status(never).ir_moadian_status, "")

		# the queue gives a cancellation time to be amended before sending it
		late = invoice(4_000_000)
		accept(late)
		frappe.get_doc("Sales Invoice", late).cancel()
		frappe.db.set_single_value("Iran Localization Settings", "moadian_auto_send", 1)
		frappe.clear_document_cache("Iran Localization Settings", "Iran Localization Settings")
		original_client = sender.get_client
		from unittest.mock import patch

		with patch.object(sender, "get_client", lambda company, session=None: original_client(company, server)):
			sender.process_queue()
			self.assertEqual(status(late).ir_moadian_status, "Cancellation Pending")
			frappe.db.set_value("Sales Invoice", late, "modified", frappe.utils.add_to_date(None, hours=-1), update_modified=False)
			sender.process_queue()  # sends
			sender.process_queue()  # checks
		self.assertEqual(status(late).ir_moadian_status, "Cancelled")

	def _make_payroll_assignment(self, *, plain=False):
		if "hrms" not in frappe.get_installed_apps():
			self.skipTest("Frappe HR (hrms) is not installed")
		from erpnext_iran.payroll.setup import setup_iran_payroll

		frappe.db.savepoint("payroll")
		self.addCleanup(frappe.db.rollback, save_point="payroll")
		structure = setup_iran_payroll(COMPANY)
		self.assertEqual(setup_iran_payroll(COMPANY), structure)  # running it again changes nothing
		if plain:
			frappe.get_doc(
				{"doctype": "Salary Component", "salary_component": "Plain Wage",
				 "salary_component_abbr": "PW", "type": "Earning"}
			).insert()  # fmt: skip
			ordinary = frappe.get_doc(
				{"doctype": "Salary Structure", "name": "Plain Salary", "company": COMPANY, "currency": "IRR",
				 "payroll_frequency": "Monthly", "is_active": "Yes", "earnings": [
					 {"salary_component": "Plain Wage", "abbr": "PW", "amount": 950_000, "depends_on_payment_days": 0}]}
			).insert()  # fmt: skip
			ordinary.submit()
			structure = ordinary.name
		employee = frappe.get_doc(
			{"doctype": "Employee", "first_name": "علی", "last_name": "رضایی", "gender": "Male",
			 "date_of_birth": "1990-01-01", "date_of_joining": "2023-05-01", "company": COMPANY,
			 "marital_status": "Married", "ir_children": 2, "ir_national_id": VALID_NATIONAL_CODE,
			 "ir_insurance_number": "0012345678", "status": "Active", "ir_father_name": "حسن",
			 "ir_id_number": "1234", "ir_id_issue_place": "تهران", "ir_ss_job_code": "123456"}
		).insert()  # fmt: skip
		assignment = frappe.get_doc(
			{"doctype": "Salary Structure Assignment", "employee": employee.name, "salary_structure": structure,
			 "company": COMPANY, "from_date": "2026-03-21", "base": 10_000_000, "currency": "IRR"}
		).insert()  # fmt: skip
		assignment.submit()
		return employee, assignment, structure

	def _unconfigured_payroll_year(self):
		year = 1406
		while frappe.db.exists("IR Payroll Year", str(year)):
			year += 1
		setup_company(COMPANY, create_taxes=0, jalali_year=year, create_holiday_list=1)
		return year

	def test_payroll_scope(self):
		from erpnext_iran.utils.jalali_periods import period_range

		employee, _, _ = self._make_payroll_assignment(plain=True)
		year = self._unconfigured_payroll_year()

		def make_slip(month):
			start, end = period_range(year, month)
			return frappe.get_doc(
				{"doctype": "Salary Slip", "employee": employee.name, "posting_date": end,
				 "start_date": start, "end_date": end, "payroll_frequency": "Monthly"}
			).insert()  # fmt: skip

		slip = make_slip("1")
		slip.submit()
		self.assertEqual(slip.net_pay, 950_000)
		# A custom component can opt in without using the standard structure or a payroll role.
		frappe.db.set_value("Salary Component", "Plain Wage", "ir_taxable", 1)
		with self.assertRaisesRegex(frappe.ValidationError, str(year)):
			make_slip("2").submit()

	def test_payroll_requires_annual_settings(self):
		from erpnext_iran.payroll import dsk, lists
		from erpnext_iran.utils.jalali_periods import period_range

		employee, _, _ = self._make_payroll_assignment()
		year = self._unconfigured_payroll_year()
		start, end = period_range(year, "1")
		slip = frappe.get_doc(
			{"doctype": "Salary Slip", "employee": employee.name, "posting_date": end, "start_date": start,
			 "end_date": end, "payroll_frequency": "Monthly", "ir_overtime_hours": 10, "ir_payroll_year": "1405"}
		).insert()  # fmt: skip
		self.assertFalse(slip.ir_payroll_year)
		with self.assertRaisesRegex(frappe.ValidationError, str(year)):
			slip.submit()
		slip.reload()
		self.assertEqual(slip.docstatus, 0)
		filters = {"company": COMPANY, "jalali_year": year, "month": "1"}
		with self.assertRaisesRegex(frappe.ValidationError, str(year)):
			lists.get_slips({**filters, "include_drafts": 1})

		# Synthetic parameters. An empty tax table is different from an explicit zero rate.
		rules = frappe.get_doc(
			{"doctype": "IR Payroll Year", "jalali_year": year, "daily_minimum_wage": 1_000_000,
			 "food_allowance": 2_000_000, "employee_insurance_rate": 5, "employer_insurance_rate": 20,
			 "insurance_ceiling_days": 8}
		).insert()  # fmt: skip
		with self.assertRaisesRegex(frappe.ValidationError, str(year)):
			slip.submit()
		rules.append("tax_brackets", {"from_amount": 0, "rate": 0})
		rules.employer_insurance_rate = 0
		rules.save()
		slip.reload()
		with self.assertRaisesRegex(frappe.ValidationError, str(year)):
			slip.submit()
		rules.employer_insurance_rate = 20
		rules.save()
		slip.reload()
		slip.submit()
		self.assertEqual(slip.ir_payroll_year, str(year))
		self.assertEqual(slip.ir_employee_insurance, 31 * 8_000_000 * 0.05)
		self.assertEqual(slip.ir_salary_tax, 0)
		self.assertEqual(next(r.amount for r in slip.earnings if r.abbr == "IR_F"), 2_000_000)
		frappe.db.set_value("Company", COMPANY, "ir_ss_workshop_code", "1234567890")
		kar, _ = dsk.build(filters)
		self.assertEqual(int(read_dbf(kar)[0]["DSK_RATE"]), 20)

		# Creating settings later cannot repair previously submitted slips.
		for link in (None, "1405"):
			frappe.db.set_value("Salary Slip", slip.name, "ir_payroll_year", link)
			for report in (lists.get_slips, dsk.build):
				with self.assertRaisesRegex(frappe.ValidationError, str(year)):
					report(filters)

	def test_payroll(self):
		from erpnext_iran.erpnext_iran.report.ir_insurance_list import ir_insurance_list
		from erpnext_iran.erpnext_iran.report.ir_salary_tax_list import ir_salary_tax_list
		from erpnext_iran.payroll import dsk, lists
		from erpnext_iran.utils.iran_system import encode

		employee, assignment, structure = self._make_payroll_assignment()

		# Aban 1405: 30 days, 10 hours of overtime
		slip = frappe.get_doc(
			{"doctype": "Salary Slip", "employee": employee.name, "posting_date": "2026-11-21",
			 "start_date": "2026-10-23", "end_date": "2026-11-21", "payroll_frequency": "Monthly",
			 "ir_overtime_hours": 10}
		).insert()  # fmt: skip
		amounts = {row.abbr: row.amount for row in slip.earnings + slip.deductions}
		self.assertEqual(slip.total_working_days, 30)
		self.assertEqual(amounts["IR_B"], 300_000_000)  # daily wage x 30
		self.assertEqual(amounts["IR_H"], 30_000_000)
		self.assertEqual(amounts["IR_F"], 22_000_000)
		self.assertEqual(amounts["IR_M"], 5_000_000)  # married
		self.assertEqual(amounts["IR_C"], 2 * 3 * 5_541_850)  # two children, 3 days of minimum wage each
		self.assertEqual(amounts["IR_S"], 3 * 5_000_000)  # three full years of service
		self.assertEqual(amounts["IR_OT"], round(10 * 10_000_000 / 7.33 * 1.4))
		gross = sum(amounts[a] for a in ("IR_B", "IR_H", "IR_F", "IR_M", "IR_C", "IR_S", "IR_OT"))
		self.assertEqual(slip.gross_pay, gross)

		insurable = gross - amounts["IR_C"]  # child allowance is not insurable
		self.assertEqual(slip.ir_insurable_wage, insurable)
		self.assertEqual(amounts["IR_SS"], round(insurable * 0.07))
		self.assertEqual(slip.ir_employer_insurance, round(insurable * 0.23))
		fraction = frappe.db.get_value("IR Payroll Year", "1405", "exempt_insurance_fraction")
		taxable = gross - round(amounts["IR_SS"] * fraction)
		self.assertEqual(slip.ir_taxable_income, taxable)
		self.assertEqual(amounts["IR_TAX"], round((taxable - 400_000_000) * 0.10))  # first taxed step
		self.assertEqual(slip.net_pay, gross - amounts["IR_SS"] - amounts["IR_TAX"])
		slip.submit()

		filters = {"company": COMPANY, "jalali_year": 1405, "month": "8"}
		row = next(r for r in ir_insurance_list.execute(filters)[1] if r.get("name") == slip.name)
		self.assertEqual((row["payment_days"], row["daily_wage"], row["ir_insurance_number"]), (30, 10_000_000, "0012345678"))
		self.assertEqual(row["insurable_benefits"], insurable - 300_000_000)
		self.assertEqual(row["ceiling_adjustment"], 0)
		self.assertEqual(row["total_insurance"], amounts["IR_SS"] + slip.ir_employer_insurance)
		tax_row = next(r for r in ir_salary_tax_list.execute(filters)[1] if r.get("name") == slip.name)
		self.assertEqual((tax_row["ir_taxable_income"], tax_row["ir_salary_tax"]), (taxable, amounts["IR_TAX"]))

		# the list files for the social security portal
		frappe.db.set_value("Company", COMPANY, {"ir_ss_workshop_code": "1234567890", "ir_ss_workshop_address": "تهران"})
		kar, wor = dsk.build({**filters, "list_no": "1"})
		self.assertEqual((len(kar), len(wor)), (32 + 32 * 25 + 1 + 310 + 2, 32 + 32 * 29 + 1 + 468 + 2))
		self.assertEqual(kar[29], 0x7E)
		workers = [r for r in read_dbf(wor) if r["DSW_ID1"] == "12345678"]
		self.assertEqual(len(workers), 1)
		worker = workers[0]
		self.assertEqual((worker["DSW_ID"], worker["DSW_YY"], worker["DSW_MM"], worker["DSW_LISTNO"]), ("1234567890", "5", "8", "01"))
		self.assertEqual((worker["DSW_FNAME"], worker["DSW_LNAME"], worker["DSW_SEX"]), (encode("علی"), encode("رضایی"), encode("مرد")))
		self.assertEqual((worker["DSW_BDATE"], worker["DSW_JOB"], worker["PER_NATCOD"]), ("13681011", "123456", VALID_NATIONAL_CODE))
		self.assertEqual((worker["DSW_DD"], worker["DSW_ROOZ"], worker["DSW_MAH"]), ("30", "10000000", "300000000"))
		self.assertEqual((int(worker["DSW_INC"]), int(worker["DSW_SPOUSE"])), (amounts["IR_S"], amounts["IR_M"]))
		self.assertEqual(int(worker["DSW_MASH"]), insurable)
		self.assertEqual(int(worker["DSW_MAZ"]), insurable - 300_000_000 - amounts["IR_S"] - amounts["IR_M"])
		self.assertEqual(int(worker["DSW_MAZ"]), row["other_insurable_benefits"])
		self.assertEqual(
			sum(int(worker[k]) for k in ("DSW_MAZ", "DSW_INC", "DSW_SPOUSE")), row["insurable_benefits"]
		)
		self.assertEqual((int(worker["DSW_TOTL"]), int(worker["DSW_BIME"])), (gross, amounts["IR_SS"]))
		workshop = read_dbf(kar)[0]
		self.assertEqual(workshop["DSK_ADRS"], encode("تهران"))
		self.assertEqual(int(workshop["DSK_BIC"]) + int(workshop["DSK_TKOSO"]), sum(
			frappe.get_all("Salary Slip", filters={"name": ["in", [s.name for s in lists.get_slips(filters)]]},
						   pluck="ir_employer_insurance")))  # fmt: skip
		self.assertEqual(int(workshop["DSK_NUM"]), len(read_dbf(wor)))

		# above the insurance ceiling: 7 daily minimum wages per day
		assignment.cancel()
		frappe.get_doc(
			{"doctype": "Salary Structure Assignment", "employee": employee.name, "salary_structure": structure,
			 "company": COMPANY, "from_date": "2026-11-22", "base": 60_000_000, "currency": "IRR"}
		).insert().submit()  # fmt: skip
		high = frappe.get_doc(
			{"doctype": "Salary Slip", "employee": employee.name, "posting_date": "2026-12-21",
			 "start_date": "2026-11-22", "end_date": "2026-12-21", "payroll_frequency": "Monthly"}
		).insert()  # fmt: skip
		ceiling = 7 * 5_541_850 * 30
		self.assertEqual(high.ir_insurable_wage, ceiling)
		high.submit()
		filters["month"] = "9"
		columns, rows = ir_insurance_list.execute(filters)
		self.assertIn("ceiling_adjustment", [column["fieldname"] for column in columns])
		row = next(r for r in rows if r.get("name") == high.name)
		self.assertEqual(row["monthly_wage"], 1_800_000_000)
		self.assertEqual(row["ceiling_adjustment"], 636_211_500)
		self.assertEqual(row["insurable_benefits"], 0)
		self.assertEqual(row["ir_insurable_wage"], ceiling)
		self.assertEqual(row["ir_employee_insurance"], round(ceiling * 0.07))
		self.assertEqual(row["ir_employer_insurance"], round(ceiling * 0.23))
		for r in rows:  # including the total
			self.assertEqual(
				r["monthly_wage"] - r["ceiling_adjustment"] + r["insurable_benefits"], r["ir_insurable_wage"]
			)

		kar, wor = dsk.build(filters)
		worker = next(r for r in read_dbf(wor) if r["DSW_ID1"] == "12345678")
		self.assertEqual(int(worker["DSW_MAH"]), row["monthly_wage"])
		self.assertEqual(int(worker["DSW_MAZ"]), 0)
		self.assertEqual((int(worker["DSW_INC"]), int(worker["DSW_SPOUSE"])), (15_000_000, 5_000_000))
		self.assertEqual(int(worker["DSW_MASH"]), row["ir_insurable_wage"])
		self.assertEqual(int(worker["DSW_BIME"]), row["ir_employee_insurance"])
		workshop = read_dbf(kar)[0]
		self.assertEqual(int(workshop["DSK_TMASH"]), rows[-1]["ir_insurable_wage"])
		self.assertEqual(int(workshop["DSK_TBIME"]), rows[-1]["ir_employee_insurance"])
		self.assertEqual(
			int(workshop["DSK_TKOSO"]) + int(workshop["DSK_BIC"]), rows[-1]["ir_employer_insurance"]
		)


def read_dbf(data):
	"""Records of a dBASE III file as {field: stripped text} (Persian fields stay Iran System bytes)."""
	count, header, _length = int.from_bytes(data[4:8], "little"), int.from_bytes(data[8:10], "little"), int.from_bytes(data[10:12], "little")
	fields, pos = [], 32
	while data[pos] != 0x0D:
		fields.append((data[pos : pos + 11].split(b"\0")[0].decode(), data[pos + 16]))
		pos += 32
	records, pos = [], header
	for _ in range(count):
		pos += 1  # deletion flag
		record = {}
		for name, size in fields:
			raw = data[pos : pos + size].strip(b" ")
			record[name] = raw.decode() if raw.isascii() else raw
			pos += size
		records.append(record)
	return records


def ensure_item(item_code, item_name, taxes=None):
	if not frappe.db.exists("Item", item_code):
		frappe.get_doc(
			{"doctype": "Item", "item_code": item_code, "item_name": item_name, "item_group": ITEM_GROUP,
			 "stock_uom": "Nos", "is_stock_item": 0, "taxes": taxes or []}
		).insert()  # fmt: skip
