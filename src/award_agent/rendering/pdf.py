"""Draw the six layouts as PDFs with a text layer (extraction design 2.1).

Every field string is drawn from the truth and its box is recorded, so photos
can cover it later (design 2.3). reportlab's invariant mode leaves out dates
and random IDs, so the same truth always gives the same bytes.
"""

from io import BytesIO

from reportlab.lib.pagesizes import A4, landscape
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

from award_agent.rendering.truth import PayslipTruth, Printed, RosterTruth, Shown

Box = tuple[float, float, float, float]  # x0, y0, x1, y1 in points, origin bottom left


class Page:
    def __init__(self, size: tuple[float, float], font: str = "Helvetica") -> None:
        self.size = size
        self._buffer = BytesIO()
        self.canvas = canvas.Canvas(self._buffer, pagesize=size, invariant=1)
        self.font = font
        self.boxes: dict[str, Box] = {}

    def _draw(
        self, x: float, y: float, s: str, size: float, bold: bool, align: str
    ) -> Box:
        font = f"{self.font}-Bold" if bold else self.font
        if self.font == "Courier" and bold:
            font = "Courier-Bold"
        self.canvas.setFont(font, size)
        width = stringWidth(s, font, size)
        x0 = {"left": x, "right": x - width, "centre": x - width / 2}[align]
        self.canvas.drawString(x0, y, s)
        return (x0, y - size * 0.25, x0 + width, y + size * 0.85)

    def text(self, x, y, s, size=9, bold=False, align="left") -> None:
        self._draw(x, y, s, size, bold, align)

    def field(
        self, path: str, f: Printed, x, y, size=9, bold=False, align="left"
    ) -> None:
        if f.status is Shown.MISSING:
            return
        self.boxes[path] = self._draw(x, y, f.text, size, bold, align)

    def rule(self, x0, y, x1, width=0.6) -> None:
        self.canvas.setLineWidth(width)
        self.canvas.line(x0, y, x1, y)

    def shade(self, x0, y0, x1, y1, grey=0.9) -> None:
        self.canvas.setFillGray(grey)
        self.canvas.rect(x0, y0, x1 - x0, y1 - y0, stroke=0, fill=1)
        self.canvas.setFillGray(0)

    def frame(self, x0, y0, x1, y1, width=0.6) -> None:
        self.canvas.setLineWidth(width)
        self.canvas.rect(x0, y0, x1 - x0, y1 - y0, stroke=1, fill=0)

    def finish(self) -> bytes:
        self.canvas.showPage()
        self.canvas.save()
        return self._buffer.getvalue()


# --- Payslips --------------------------------------------------------------------


def _payslip_table(
    page: Page, t: PayslipTruth, top: float, cols, headers, row_h=16
) -> float:
    left, right = 50, page.size[0] - 50
    page.shade(left, top - 4, right, top + 12)
    for (x, align), h in zip(cols, headers, strict=True):
        page.text(x, top, h, bold=True, align=align)
    y = top - row_h
    for i, line in enumerate(t.lines):
        for (x, align), name in zip(
            cols, ("label", "quantity", "rate", "amount"), strict=True
        ):
            page.field(f"lines[{i}].{name}", getattr(line, name), x, y, align=align)
        y -= row_h
    page.rule(left, y + row_h - 5, right)
    return y


def payslip_a(t: PayslipTruth) -> Page:
    page = Page(A4)
    w, h = page.size
    page.text(50, h - 70, "PAYSLIP", size=18, bold=True)
    page.rule(50, h - 80, w - 50, width=1.2)
    rows = [
        ("Employer", "employer_code", t.employer_code),
        ("Employee", "employee_code", t.employee_code),
        ("Classification", "classification", t.classification),
        ("Pay frequency", "frequency", t.frequency),
        ("Pay date", "pay_date", t.pay_date),
    ]
    y = h - 105
    for label, path, f in rows:
        page.text(50, y, label, bold=True)
        page.field(path, f, 160, y)
        y -= 15
    page.text(50, y, "Pay period", bold=True)
    page.field("period_start", t.period_start, 160, y)
    page.text(222, y, "to")
    page.field("period_end", t.period_end, 240, y)
    cols = [(55, "left"), (330, "right"), (430, "right"), (540, "right")]
    y = _payslip_table(
        page, t, y - 40, cols, ("Description", "Hours / units", "Rate", "Amount")
    )
    page.text(330, y - 10, "Gross pay", size=11, bold=True)
    page.field("gross", t.gross, 540, y - 10, size=11, bold=True, align="right")
    return page


def payslip_b(t: PayslipTruth) -> Page:
    page = Page(A4)
    w, h = page.size
    page.frame(40, h - 150, w - 40, h - 40)
    page.text(55, h - 65, "Pay Advice", size=16, bold=True)
    page.text(w - 55, h - 65, "Employer ref:", align="right")
    page.field(
        "employer_code", t.employer_code, w - 55, h - 80, bold=True, align="right"
    )
    left = [
        ("Emp ID:", "employee_code", t.employee_code),
        ("Award class:", "classification", t.classification),
    ]
    right = [
        ("Period from", "period_start", t.period_start),
        ("Period to", "period_end", t.period_end),
        ("Paid on", "pay_date", t.pay_date),
    ]
    y = h - 100
    for label, path, f in left:
        page.text(55, y, label)
        page.field(path, f, 125, y, bold=True)
        y -= 14
    y = h - 100
    for label, path, f in right:
        page.text(340, y, label)
        page.field(path, f, 410, y, bold=True)
        y -= 14
    cols = [(55, "left"), (330, "right"), (440, "right"), (545, "right")]
    y = _payslip_table(page, t, h - 190, cols, ("Earnings", "Qty", "Rate", "Total"))
    page.text(440, y - 10, "Total gross", bold=True, align="right")
    page.field("gross", t.gross, 545, y - 10, bold=True, align="right")
    return page


def payslip_c(t: PayslipTruth) -> Page:
    page = Page(A4)
    w, h = page.size
    page.shade(0, h - 95, w, h, grey=0.82)
    page.text(50, h - 60, "Statement of Earnings", size=17, bold=True)
    page.text(w - 50, h - 50, "Employer", align="right")
    page.field(
        "employer_code", t.employer_code, w - 50, h - 65, bold=True, align="right"
    )
    y = h - 125
    for label, path, f in (
        ("Employee", "employee_code", t.employee_code),
        ("Position", "classification", t.classification),
        ("Pay cycle", "frequency", t.frequency),
    ):
        page.text(50, y, label)
        page.field(path, f, 130, y)
        y -= 15
    page.text(330, h - 125, "Period")
    page.field("period_start", t.period_start, 380, h - 125)
    page.text(330, h - 140, "until")
    page.field("period_end", t.period_end, 380, h - 140)
    page.text(330, h - 155, "Payment date")
    page.field("pay_date", t.pay_date, 400, h - 155)
    cols = [(55, "left"), (320, "right"), (430, "right"), (540, "right")]
    y = _payslip_table(
        page, t, y - 35, cols, ("Description", "Units", "Rate", "Amount")
    )
    page.shade(300, y - 18, w - 50, y + 2, grey=0.9)
    page.text(310, y - 12, "Gross earnings", bold=True)
    page.field("gross", t.gross, 540, y - 12, bold=True, align="right")
    return page


# --- Rosters ---------------------------------------------------------------------


def _roster_header(page: Page, t: RosterTruth, y: float, x_value: float) -> float:
    page.text(50, y, "Employee", bold=True)
    page.field("employee_code", t.employee_code, x_value, y)
    page.text(50, y - 15, "Classification", bold=True)
    page.field("classification", t.classification, x_value, y - 15)
    return y - 30


def roster_a(t: RosterTruth) -> Page:
    page = Page(A4)
    w, h = page.size
    page.text(50, h - 70, "Roster", size=18, bold=True)
    y = _roster_header(page, t, h - 100, 140)
    page.text(50, y, "Period", bold=True)
    page.field("period_start", t.period_start, 140, y)
    page.text(202, y, "to")
    page.field("period_end", t.period_end, 220, y)
    cols = [60, 160, 230, 310, 390, 530]
    headers = ["Date", "Start", "Finish", "Break start", "Break end", "Hours"]
    y -= 35
    page.shade(50, y - 4, w - 50, y + 12)
    for x, head in zip(cols, headers, strict=True):
        page.text(x, y, head, bold=True, align="right" if head == "Hours" else "left")
    for i, s in enumerate(t.shifts):
        y -= 17
        for x, name in zip(
            cols[:5],
            ("date", "start", "finish", "meal_break_start", "meal_break_end"),
            strict=True,
        ):
            page.field(f"shifts[{i}].{name}", getattr(s, name), x, y)
        page.field(f"shifts[{i}].hours_shown", s.hours_shown, cols[5], y, align="right")
    page.rule(50, y - 6, w - 50)
    return page


def roster_b(t: RosterTruth, dates) -> Page:
    """A weekly grid, days as columns. `dates` are the period's dates, so
    days off get a heading too; a shift's date is its column heading."""
    from award_agent.rendering.text import short_date

    page = Page(landscape(A4))
    w, h = page.size
    page.text(40, h - 45, "Weekly roster", size=16, bold=True)
    page.field("period_start", t.period_start, 230, h - 45)
    page.text(300, h - 45, "–")
    page.field("period_end", t.period_end, 312, h - 45)
    page.text(w - 260, h - 40, "Staff")
    page.field("employee_code", t.employee_code, w - 200, h - 40, bold=True)
    page.field("classification", t.classification, w - 200, h - 54)
    by_date = {s.date.text: (i, s) for i, s in enumerate(t.shifts)}
    col_w = (w - 80) / 7
    top = h - 80
    for week in range(len(dates) // 7):
        days = dates[week * 7 : week * 7 + 7]
        page.frame(40, top - 230, w - 40, top + 14)
        for c, d in enumerate(days):
            x = 40 + c * col_w
            page.canvas.line(x, top - 230, x, top + 14)
            label = short_date(d)
            hit = by_date.get(label)
            cx = x + col_w / 2
            if hit is None:
                page.text(cx, top, label, bold=True, align="centre")
                page.text(cx, top - 40, "OFF", size=8, align="centre")
                continue
            i, s = hit
            page.field(f"shifts[{i}].date", s.date, cx, top, bold=True, align="centre")
            page.field(f"shifts[{i}].start", s.start, cx, top - 30, align="centre")
            page.text(cx, top - 44, "to", size=8, align="centre")
            page.field(f"shifts[{i}].finish", s.finish, cx, top - 58, align="centre")
            if (
                s.meal_break_start.status is not Shown.MISSING
                or s.meal_break_start.text
            ):
                page.text(cx, top - 85, "Break", size=8, align="centre")
                page.field(
                    f"shifts[{i}].meal_break_start",
                    s.meal_break_start,
                    cx,
                    top - 98,
                    size=8,
                    align="centre",
                )
                page.text(cx, top - 110, "–", size=8, align="centre")
                page.field(
                    f"shifts[{i}].meal_break_end",
                    s.meal_break_end,
                    cx,
                    top - 122,
                    size=8,
                    align="centre",
                )
        page.rule(40, top - 8, w - 40)
        top -= 260
    return page


def roster_c(t: RosterTruth) -> Page:
    page = Page(A4, font="Courier")
    w, h = page.size
    page.text(50, h - 60, "TIMESHEET EXPORT", size=13, bold=True)
    page.text(50, h - 80, "EMPLOYEE")
    page.field("employee_code", t.employee_code, 160, h - 80)
    page.text(50, h - 94, "CLASS")
    page.field("classification", t.classification, 160, h - 94)
    page.text(50, h - 108, "PERIOD")
    page.field("period_start", t.period_start, 160, h - 108)
    page.text(232, h - 108, "-")
    page.field("period_end", t.period_end, 246, h - 108)
    cols = [50, 150, 210, 270, 360]
    y = h - 140
    for x, head in zip(
        cols, ("DATE", "IN", "OUT", "BREAK OUT", "BREAK IN"), strict=True
    ):
        page.text(x, y, head, bold=True)
    page.rule(50, y - 5, w - 50)
    for i, s in enumerate(t.shifts):
        y -= 15
        for x, name in zip(
            cols,
            ("date", "start", "finish", "meal_break_start", "meal_break_end"),
            strict=True,
        ):
            page.field(f"shifts[{i}].{name}", getattr(s, name), x, y)
    page.rule(50, y - 6, w - 50)
    return page
