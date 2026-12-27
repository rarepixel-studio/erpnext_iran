"""Full Jalali fiscal years and ERPNext's automatic year-end rollover."""

import frappe
from erpnext.accounts.doctype.fiscal_year.fiscal_year import FiscalYear
from frappe import _
from frappe.utils import add_days, getdate

from erpnext_iran.utils.jalali import jalali_year_range, to_jalali


def _previous_year(year):
	"""Only continue full, numbered Jalali years, never an unrelated March year-end."""
	start, end = jalali_year_range(year - 1)
	name = frappe.db.get_value(
		"Fiscal Year",
		{"name": str(year - 1), "year_start_date": start, "year_end_date": end, "is_short_year": 0},
	)
	if name:
		return frappe.get_doc("Fiscal Year", name)


class JalaliFiscalYear(FiscalYear):
	def validate_dates(self):
		if not self.is_short_year and self.year_start_date and self.year_end_date:
			start, end = getdate(self.year_start_date), getdate(self.year_end_date)
			try:
				year = to_jalali(start)[0]
			except ValueError:
				return super().validate_dates()
			if self.year in (str(year), f"{start.year}-{end.year}") and (start, end) == jalali_year_range(year):
				# The setup wizard may use a Gregorian range as the name. Only the
				# anniversary check differs. FiscalYear.validate still checks overlaps.
				self.validate_from_to_dates("year_start_date", "year_end_date")
				return
			if self.year == str(year):
				frappe.throw(
					_("Fiscal Year {0} does not match the Jalali calendar").format(year),
					frappe.exceptions.InvalidDates,
				)
		super().validate_dates()

	def before_insert(self):
		# ERPNext prepares a Gregorian successor. Correct it before the year field
		# is used as the document name, only for the same set of companies.
		if not self.auto_created or not self.year_start_date or self.is_short_year:
			return
		try:
			year, month, day = to_jalali(self.year_start_date)
		except ValueError:
			return
		if (month, day) != (1, 1) or self.year == str(year):
			return
		previous = _previous_year(year)
		if not previous:
			return
		if {r.company for r in previous.companies} == {r.company for r in self.companies}:
			self.year = str(year)
			self.year_start_date, self.year_end_date = jalali_year_range(year)
		elif not self.companies and not previous.disabled and frappe.__version__.startswith("15."):
			self._scope_shared_rollover(previous.year_end_date)

	def _scope_shared_rollover(self, previous_end):
		# Unlike v16, v15 picks whichever year starts later. Limit a new shared
		# rollover to companies without their own year so it cannot shadow one.
		years = frappe.get_all(
			"Fiscal Year",
			filters={"year_end_date": [">=", previous_end], "year_start_date": ["<=", self.year_end_date]},
			pluck="name",
		)
		assigned = set(frappe.get_all("Fiscal Year Company", filters={"parent": ["in", years]}, pluck="company"))
		for company in frappe.get_all("Company", pluck="name"):
			if company not in assigned:
				self.append("companies", {"company": company})
		if not self.companies:
			# An empty list means all companies. ERPNext skips conflicting rollovers.
			raise frappe.NameError("No company needs the shared fiscal year")


def ensure_jalali_fiscal_year():
	"""Cover missed scheduler runs and sites where a Gregorian name already exists.

	ERPNext can skip the insert entirely when another company has the Gregorian
	year name. Use the same three-day lead time and never rewrite existing years.
	"""
	# The next year starts one day after the last day checked by ERPNext.
	year = to_jalali(add_days(getdate(), 4))[0]
	if frappe.db.exists("Fiscal Year", str(year)):
		return
	previous = _previous_year(year)
	if not previous or previous.disabled:
		return
	doc = frappe.new_doc("Fiscal Year")
	doc.year = str(year)
	doc.year_start_date, doc.year_end_date = jalali_year_range(year)
	doc.auto_created = 1
	for row in previous.companies:
		doc.append("companies", {"company": row.company})
	# The native daily job may finish the same insert while this job is running.
	frappe.db.savepoint("jalali_rollover")
	try:
		doc.insert(ignore_permissions=True)
	except frappe.DuplicateEntryError:
		frappe.db.rollback(save_point="jalali_rollover")
