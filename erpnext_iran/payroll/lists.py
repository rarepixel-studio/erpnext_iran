"""Rows for the monthly social security and salary tax lists, from submitted Salary Slips."""

import frappe
from frappe import _
from frappe.utils import flt

from erpnext_iran.payroll.core import insurance_breakdown
from erpnext_iran.payroll.salary_slip import payroll_year
from erpnext_iran.utils.jalali_periods import period_range


def get_slips(filters):
	filters = frappe._dict(filters or {})
	if not filters.company or not filters.jalali_year or not filters.month:
		frappe.throw(_("Company, Jalali Year and Month are required"))
	if "hrms" not in frappe.get_installed_apps():
		frappe.throw(_("Install the Frappe HR (hrms) app first"))
	from_date, to_date = period_range(int(filters.jalali_year), str(filters.month))
	docstatus = ["in", [0, 1]] if filters.include_drafts else 1
	slips = frappe.get_all(
		"Salary Slip",
		filters={"company": filters.company, "docstatus": docstatus, "start_date": ["between", [from_date, to_date]]},
		fields=["name", "employee", "employee_name", "payment_days", "gross_pay", "ir_payroll_year", "ir_insurable_wage",
				"ir_employee_insurance", "ir_employer_insurance", "ir_taxable_income", "ir_salary_tax"],  # fmt: skip
		order_by="employee_name",
	)
	if not slips:
		return []
	year = payroll_year(from_date, required=True)
	for slip in slips:
		if slip.ir_payroll_year != year.name:
			frappe.throw(
				_("Recalculate Salary Slip {0} with IR Payroll Year {1} before exporting.").format(slip.name, year.name)
			)

	employees = {
		e.name: e
		for e in frappe.get_all(
			"Employee",
			filters={"name": ["in", [s.employee for s in slips]]},
			fields=["name", "ir_national_id", "ir_insurance_number"],
		)
	}
	parts = {}
	for row in frappe.get_all(
		"Salary Detail",
		filters={
			"parenttype": "Salary Slip",
			"parentfield": "earnings",
			"parent": ["in", [s.name for s in slips]],
			"abbr": ["in", ["IR_B", "IR_S", "IR_M"]],
		},
		fields=["parent", "abbr", "amount"],
	):
		amounts = parts.setdefault(row.parent, {})
		amounts[row.abbr] = amounts.get(row.abbr, 0) + flt(row.amount)

	for slip in slips:
		employee = employees.get(slip.employee) or frappe._dict()
		slip.ir_national_id = employee.ir_national_id
		slip.ir_insurance_number = employee.ir_insurance_number
		amounts = parts.get(slip.name, {})
		slip.update(
			insurance_breakdown(
				slip.ir_insurable_wage, amounts.get("IR_B"), amounts.get("IR_S"), amounts.get("IR_M")
			)
		)
		slip.daily_wage = slip.monthly_wage / flt(slip.payment_days) if slip.payment_days else 0
		slip.total_insurance = flt(slip.ir_employee_insurance) + flt(slip.ir_employer_insurance)
		slip.exempt_insurance = flt(slip.gross_pay) - flt(slip.ir_taxable_income)
	return slips


def total_row(rows, label, fields):
	row = {field: sum(flt(r.get(field)) for r in rows) for field in fields}
	row.update(employee_name=label, bold=1)
	return row
