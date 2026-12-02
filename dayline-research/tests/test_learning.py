import tempfile
import unittest
from datetime import datetime,timezone,timedelta
from pathlib import Path
from dayline_research.research.learning import ObservationStore,promotion_check
from dayline_research.research.context import IndustryEvidence,overlay


class LearningTests(unittest.TestCase):
    def test_observations_immutable_and_outcomes_must_mature(self):
        with tempfile.TemporaryDirectory() as directory:
            store=ObservationStore(Path(directory)/'observations.sqlite3')
            try:
                row=('a','2026-10-01','sh.600000','m1',1,.5,{'r5':.1})
                store.record(*row)
                store.record(*row)
                with self.assertRaises(ValueError):
                    store.record(*row[:5],.6,row[6])
                calendar=['2026-10-01','2026-10-02','2026-10-03']
                with self.assertRaises(ValueError):
                    store.settle('a','2026-10-02','2026-10-03',.1,'proxy',calendar)
                store.settle('a','2026-10-03','2026-10-03',.1,'proxy',calendar)
                self.assertEqual(store.connection.execute('SELECT count(*) FROM outcomes').fetchone()[0],1)
            finally:
                store.close()

    def test_future_industry_text_cannot_change_technical_probability(self):
        now=datetime(2026,10,29,tzinfo=timezone.utc)
        ev=IndustryEvidence('https://example.org/source',now,now+timedelta(days=1),1.,1.,'test')
        result=overlay(.6,[ev],now,.2)
        self.assertEqual(result['technical_probability'],.6)
        self.assertEqual(result['industry_delta'],0)
        self.assertFalse(result['reference_score_is_probability'])

    def test_no_automatic_promotion_on_missing_or_bad_results(self):
        self.assertFalse(promotion_check({})['eligible'])
        result=promotion_check(dict(fresh_test_after_training=True,matured_trades=120,
            brier=.3,champion_brier=.25,max_drawdown=-.1,champion_max_drawdown=-.1,
            cost_stress_return=.1,unsupported_held=0,t1_violations=0))
        self.assertFalse(result['eligible'])
        self.assertFalse(result['automatic_promotion'])


if __name__=='__main__':
    unittest.main()
