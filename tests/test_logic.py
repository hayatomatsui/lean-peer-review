import tempfile
import unittest
from pathlib import Path

from leanreview import logic
from leanreview.logic import FormulaError, analyze, parse, show


class ParseTest(unittest.TestCase):
    def test_precedence_and_display(self):
        f = parse("A & B -> ~C | D")
        self.assertEqual(show(f), "A ∧ B → ¬C ∨ D")
        self.assertEqual(logic.to_lean(f), "((A ∧ B) → (¬C ∨ D))")

    def test_implication_is_right_associative(self):
        self.assertEqual(show(parse("A → B → C")), "A → B → C")
        self.assertEqual(show(parse("(A → B) → C")), "(A → B) → C")

    def test_rejects_reserved_and_garbage(self):
        for bad in ["True", "hp_1", "A ∧", "A B", "(A", "真摯さ"]:
            with self.assertRaises(FormulaError):
                parse(bad)


class AnalyzeTest(unittest.TestCase):
    def test_modus_ponens_is_valid(self):
        a = analyze([("P1", parse("A → B")), ("P2", parse("A"))], parse("B"))
        self.assertTrue(a.valid and a.consistent)
        self.assertEqual(a.redundant, [])

    def test_affirming_the_consequent_has_countermodel(self):
        a = analyze([("P1", parse("A → B")), ("P2", parse("B"))], parse("A"))
        self.assertFalse(a.valid)
        self.assertEqual(a.countermodel, {"A": False, "B": True})

    def test_inconsistent_premises(self):
        a = analyze([("P1", parse("A")), ("P2", parse("¬A"))], parse("B"))
        self.assertFalse(a.consistent)

    def test_redundant_and_circular(self):
        a = analyze([("P1", parse("A")), ("P2", parse("C")), ("P3", parse("A → B"))], parse("B"))
        self.assertEqual(a.redundant, ["P2"])
        b = analyze([("P1", parse("B"))], parse("B"))
        self.assertEqual(b.circular, ["P1"])

    def test_too_many_atoms(self):
        src = " ∧ ".join("A%d" % i for i in range(logic.MAX_ATOMS + 1))
        with self.assertRaises(FormulaError):
            analyze([], parse(src))


@unittest.skipUnless(logic.lean_executable(), "lean が入っていない")
class LeanTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.gloss = {"A": "雨が降る", "B": "道が濡れる", "C": "傘を持つ"}

    def test_valid_argument_is_proved(self):
        prem = [("P1", parse("A → B"), "雨なら濡れる"), ("P2", parse("¬B ∨ C"), "濡れるなら傘"), ("P3", parse("A"), "雨")]
        src = logic.lean_entailment_source("t_ok", ["A", "B", "C"], self.gloss, prem, parse("C"))
        r = logic.run_lean(src, self.dir / "ok.lean")
        self.assertTrue(r["ok"], r["output"])

    def test_invalid_argument_is_not_proved(self):
        prem = [("P1", parse("A → B"), ""), ("P2", parse("B"), "")]
        src = logic.lean_entailment_source("t_bad", ["A", "B"], self.gloss, prem, parse("A"))
        r = logic.run_lean(src, self.dir / "bad.lean")
        self.assertFalse(r["ok"])

    def test_countermodel_is_confirmed(self):
        prem = [("P1", parse("A → B"), ""), ("P2", parse("B"), "")]
        src = logic.lean_countermodel_source("t_cm", self.gloss, prem, parse("A"), {"A": False, "B": True})
        r = logic.run_lean(src, self.dir / "cm.lean")
        self.assertTrue(r["ok"], r["output"])

    def test_wrong_countermodel_is_rejected(self):
        prem = [("P1", parse("A → B"), ""), ("P2", parse("B"), "")]
        src = logic.lean_countermodel_source("t_cm2", self.gloss, prem, parse("A"), {"A": True, "B": True})
        r = logic.run_lean(src, self.dir / "cm2.lean")
        self.assertFalse(r["ok"])

    def test_inconsistency_is_proved(self):
        prem = [("P1", parse("A ↔ ¬B"), ""), ("P2", parse("A ∧ B"), "")]
        src = logic.lean_entailment_source("t_inc", ["A", "B"], self.gloss, prem, None)
        r = logic.run_lean(src, self.dir / "inc.lean")
        self.assertTrue(r["ok"], r["output"])

    def test_eight_atoms_finish(self):
        names = ["A%d" % i for i in range(8)]
        prem = [("P%d" % i, parse("%s → %s" % (names[i], names[i + 1])), "") for i in range(7)]
        prem.append(("P7", parse(names[0]), ""))
        src = logic.lean_entailment_source("t_chain", names, {}, prem, parse(names[7]))
        r = logic.run_lean(src, self.dir / "chain.lean")
        self.assertTrue(r["ok"], r["output"])


if __name__ == "__main__":
    unittest.main()
