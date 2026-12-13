import unittest

from radar import amounts, changes
from test_changes import page
from test_columns import rows


def products(value, total, caption="연결", unit="백만원"):
    pct = value * 100 // total
    body = rows(["품목", "매출액(비율)"], ["품목가", f"{value} ({pct}%)"],
                ["품목나", f"{total-value} ({100-pct}%)"], ["합계", f"{total} (100%)"])
    return page(body).replace("<table>", f"{caption} (단위: {unit})<table>")


def reference(current="90", before="100", end="600", name="품목가", note=""):
    data = rows(["품목", "2025년", "2024년"], [name, current, before],
                ["품목나", "510", "900"], ["합계", end, "1,000"])
    return ('<p class="section-2">4. 매출 및 수주상황</p>'
            + "가. 매출실적 (단위 : 백만원)<table>" + data + "</table>" + note)


class CrossTableTests(unittest.TestCase):
    def setUp(self):
        self.old = products(100, 1000)
        self.new = products(90, 600)

    def compare(self, ref, old=None):
        return changes.compare(old or self.old, self.new + ref, 2025)

    def test_reverse_years_and_direct_measurements(self):
        result = self.compare(reference())
        self.assertEqual(result["changes"][0]["delta"], 5)
        item = result["sales"][0]
        self.assertEqual((item["delta"], item["growth"]), (-10_000_000, -10))
        self.assertEqual(result["target"]["sales"]["reference"]["columns"], [3, 2])
        self.assertEqual(item["current"]["reference_row"], 2)
        self.assertEqual(item["current"]["reference_current"]["raw"], "90")

    def test_do_not_admit_on_total_or_name_alone(self):
        for ref in (reference("91"), reference(before="101"), reference(name="품목다"),
                    reference(current="-"), reference(name="품목나")):
            with self.subTest(ref=ref):
                first = self.compare(ref)["sales"][0]
                self.assertNotIn("delta", first)

    def test_invalid_proof_preserves_share(self):
        ref = reference()
        for candidate in ("", ref + ref, reference(end="601"), ref.replace("2024년", "제5기"),
                          ref.replace("2025년", "2025년 3분기"), ref.replace("백만원", "천원"),
                          ref.replace("매출실적", "매출전망"), ref.replace("매출실적", "별도 매출실적"),
                          ref.replace("매출실적", "매출실적 USD"),
                          ref.replace("매출실적", "종속회사 매출실적"), ref.replace("4.", "5.")):
            with self.subTest(candidate=candidate):
                result = self.compare(candidate)
                self.assertFalse(any("delta" in item for item in result["sales"]))
                self.assertEqual(result["changes"][0]["delta"], 5)
        self.assertNotIn("delta", self.compare(ref, products(100, 1000, "별도"))["sales"][0])

    def test_precision_and_direction(self):
        result = self.compare(reference())
        a = result["sales"][0]
        self.assertIsNone(amounts.divergence(result, a))
        a["current"]["current"]["won"] = 120_000_000
        a["delta"] = 20_000_000
        self.assertEqual(amounts.divergence(result, a), "품목 증가·합계 감소")
        self.assertIsNone(amounts.divergence(dict(result, error="failed"), a))
        a["current"]["current"]["won"] = 101_000_000
        a["delta"] = 1_000_000
        self.assertIsNone(amounts.divergence(result, a))
        a["current"]["current"]["won"] = 90_000_000
        a["delta"] = -10_000_000
        result["target"]["sales"]["current"]["total"]["won"] = 1_500_000_000
        a["total_delta"] = 500_000_000
        self.assertEqual(amounts.divergence(result, a), "품목 감소·합계 증가")
