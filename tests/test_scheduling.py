"""Concurrent repair lessons compete for the same specimens in one teaching slot."""
from runtime.errors import BusinessError
from tests.workshop import WorkshopCase


class SchedulingTests(WorkshopCase):
    def recommend(self,*rows,slot="SAT-AM"):
        return self.call("lesson-recommend",{"slot":slot,"instructor":"I One",
                                             "lessons":[{"lesson":name,**fields} for name,fields in rows]})

    def adopt(self,recommendation,plan="PLAN-ONE"):
        return self.call("lesson-adopt",{"recommendation":recommendation,"plan":plan})

    def placed(self,result):
        return {item["lesson"]:[row["serial"] for row in item["evidence"]] for item in result["placed"]}

    def tooth(self,**fields):
        return {"query":"spur","mode":"view","minutes":22,"themes":["THEME-TOOTH"],**fields}

    def test_every_mandatory_theme_is_needed_and_the_time_is_summed(self):
        single=self.recommend(("KIT-ONE",self.tooth()))
        self.assertEqual(self.placed(single)["KIT-ONE"],["GEAR-MILL"])
        pair=self.recommend(("KIT-PAIR",{"query":"spur tooth","mode":"view","minutes":22,
                                         "themes":["THEME-TOOTH","THEME-EDGE"]}))
        self.assertEqual([row["serial"] for row in pair["placed"][0]["evidence"]],
                         ["GEAR-MILL","GEAR-SAW"])
        self.assertEqual(pair["placed"][0]["minutes"],15)
        short=self.recommend(("KIT-SHORT",{"query":"spur tooth","mode":"view","minutes":10,
                                           "themes":["THEME-TOOTH","THEME-EDGE"]}))
        self.assertEqual(short["placed"],[])
        self.assertIn("remaining lesson time",short["unplaced"][0]["reason"])

    def test_missing_theme_is_reported_separately(self):
        missing=self.recommend(("KIT-MISSING",{"query":"spur","mode":"view","minutes":22,
                                               "themes":["THEME-TOOTH","THEME-EDGE"]}))
        self.assertEqual(missing["unplaced"][0]["missing_themes"],["THEME-EDGE"])

    def test_seats_the_most_classes_then_the_best_matches(self):
        result=self.recommend(
            ("KIT-EXACT",{"query":"GEAR-FAN","mode":"view","minutes":40,"themes":["THEME-TOOTH"]}),
            ("KIT-WEAK",{"query":"spur ratchet","mode":"view","minutes":40,"themes":["THEME-TOOTH"]}),
            ("KIT-MILL",{"query":"hobbnig watermill","mode":"view","minutes":40,"themes":["THEME-TOOTH"]}),
        )
        self.assertEqual(result["placed_count"],2)
        self.assertEqual(sorted(self.placed(result)),["KIT-EXACT","KIT-MILL"])

    def test_specimen_is_lent_to_one_classroom_per_slot(self):
        one=self.tooth()
        first=self.recommend(("KIT-ONE",one))
        second=self.recommend(("KIT-TWO",one))
        self.adopt(first["recommendation"],"PLAN-A")
        with self.assertRaisesRegex(BusinessError,"already lent"):
            self.adopt(second["recommendation"],"PLAN-B")
        avoided=self.recommend(("KIT-THREE",one))
        self.assertEqual(avoided["avoided"],["GEAR-MILL"])

    def test_recommendation_holds_nothing_until_adopted(self):
        one=self.tooth()
        first=self.recommend(("KIT-ONE",one))
        second=self.recommend(("KIT-TWO",one))
        self.assertEqual(second["avoided"],[])
        self.assertEqual(self.placed(second)["KIT-TWO"],["GEAR-MILL"])
        kept=self.adopt(first["recommendation"],"PLAN-A")
        self.assertEqual(self.call("lesson-plan",{"plan":"PLAN-A"})["state"],"booked")
        self.assertTrue(all(row["state"]=="pending" for row in kept["loans"]))
        with self.assertRaisesRegex(BusinessError,"already lent"):
            self.adopt(second["recommendation"],"PLAN-B")

    def test_touch_classroom_only_gets_touch_cleared_gear(self):
        view=self.recommend(("KIT-TOUCH",self.tooth(query="GEAR-FAN",mode="touch")))
        self.assertEqual(view["unplaced"][0]["missing_themes"],["THEME-TOOTH"])
        hands=self.recommend(("KIT-TOUCH",self.tooth(query="hobbnig spur",mode="touch")))
        self.assertEqual(self.placed(hands)["KIT-TOUCH"],["GEAR-MILL"])

    def test_missing_loan_receipt_is_retried_without_double_lending(self):
        result=self.recommend(("KIT-ONE",self.tooth()))
        plan=self.adopt(result["recommendation"],"PLAN-A")
        serial=plan["loans"][0]["serial"]
        first=self.call("loan-receipt",{"plan":"PLAN-A","specimen":serial,"receipt":"RCP-A"})
        again=self.call("loan-receipt",{"plan":"PLAN-A","specimen":serial,"receipt":"RCP-A"})
        self.assertEqual([row["state"] for row in first["loans"]],
                         [row["state"] for row in again["loans"]])
        self.assertEqual(len(plan["loans"]),1)
        with self.assertRaisesRegex(BusinessError,"different receipt"):
            self.call("loan-receipt",{"plan":"PLAN-A","specimen":serial,"receipt":"RCP-B"})

    def test_cancelled_plan_frees_its_specimens_for_another_classroom(self):
        one=self.tooth()
        first=self.recommend(("KIT-ONE",one))
        self.adopt(first["recommendation"],"PLAN-A")
        released=self.call("lesson-cancel",{"plan":"PLAN-A"})
        self.assertEqual(released["state"],"cancelled")
        self.assertTrue(all(row["state"]=="released" for row in released["loans"]))
        second=self.recommend(("KIT-TWO",one))
        self.assertEqual(second["avoided"],[])
        self.adopt(second["recommendation"],"PLAN-B")
        self.assertEqual(self.call("lesson-plan",{"plan":"PLAN-B"})["state"],"booked")

    def test_recommendation_replays_against_current_loans(self):
        one=self.tooth()
        stored=self.recommend(("KIT-ONE",one))
        self.adopt(stored["recommendation"],"PLAN-A")
        replayed=self.call("lesson-recommendation",{"recommendation":stored["recommendation"]})
        self.assertEqual(self.placed(replayed)["KIT-ONE"],["GEAR-FAN"])
        self.assertIn("GEAR-MILL",replayed["avoided"])

    def test_stale_recommendation_refuses_changed_physical_revision(self):
        result=self.recommend(("KIT-TOUCH",self.tooth(query="hobbnig spur",mode="touch")))
        self.preserve("isolated")
        with self.assertRaisesRegex(BusinessError,"changed"):
            self.adopt(result["recommendation"],"PLAN-A")
        self.assertEqual(self.query("GEAR-MILL")["matches"],[])

    def test_plan_lists_allocated_notes_and_unseated_classes(self):
        result=self.recommend(
            ("KIT-ONE",self.tooth()),
            ("KIT-NONE",{"query":"spur","mode":"view","minutes":22,"themes":["THEME-EDGE"]}),
        )
        self.assertEqual([item["lesson"] for item in result["unplaced"]],["KIT-NONE"])
        self.assertEqual(result["placed_count"],1)
        plan=self.call("lesson-plan",{"plan":self.adopt(result["recommendation"])["plan"]})
        self.assertEqual([item["lesson"] for item in plan["placed"]],["KIT-ONE"])
        self.assertEqual([item["lesson"] for item in plan["unplaced"]],["KIT-NONE"])

    def test_repeated_adopt_returns_the_same_plan_and_unknown_loan_is_rejected(self):
        result=self.recommend(("KIT-ONE",self.tooth()))
        first=self.adopt(result["recommendation"],"PLAN-A")
        again=self.adopt(result["recommendation"],"PLAN-A")
        self.assertEqual([row["serial"] for row in first["loans"]],
                         [row["serial"] for row in again["loans"]])
        self.assertEqual(len(again["loans"]),1)
        with self.assertRaisesRegex(BusinessError,"not lent"):
            self.call("loan-receipt",{"plan":"PLAN-A","specimen":"GEAR-FAN","receipt":"RCP-X"})
