"""Labelled synthetic retrieval acceptance through Store.find (no live ledger data)."""
import unittest

from test_v2 import V2Base


class RetrievalQualityTests(V2Base):
    def setUp(self):
        super().setUp()
        records = {
            "colour-theme": "Favourite colour for theme: indigo",
            "colour-brand": "Favourite colour for brand: green",
            "colour-chart": "Favourite colour for charts: teal",
            "dessert": "Favorite ice cream is vanilla",
            "book": "Favorite book is a science novel",
            "wardrobe": "Color choices for seasonal clothing",
            "browser-lease": "Browser isolation uses separate leased windows",
            "browser-profile": "Browser isolation requires independent profiles",
            "browser-cleanup": "Browser isolation ends with verified lease cleanup",
            "browser-update": "Browser update schedule for the stable channel",
            "container": "Container isolation uses separate network namespaces",
            "normalize-metrics": "Normalize behavior metrics before comparing cohorts",
            "normalize-rules": "Normalize behavior differences in validation rules",
            "normalize-input": "Normalize behavior labels when processing input",
            "behaviour-survey": "Behaviour survey results from the pilot",
            "normalise-images": "Normalise image dimensions before export",
        }
        self.record_ids = {key: self.legacy(text) for key, text in records.items()}

    def evaluate(self):
        positives = {
            "favorite color": {"colour-theme", "colour-brand", "colour-chart"},
            "browser isolation": {"browser-lease", "browser-profile", "browser-cleanup"},
            "behaviour normalise": {"normalize-metrics", "normalize-rules", "normalize-input"},
        }
        negative = ("color isolation", "favorite normalise", "quartz telescope")
        relevant_found = 0
        noise = 0
        false_negative_queries = 0
        for query, labels in positives.items():
            expected = {self.record_ids[label] for label in labels}
            hits = self.ids(query)
            relevant_found += len(expected.intersection(hits))
            noise += len(set(hits) - expected)
            if not hits:
                false_negative_queries += 1
        negative_hits = sum(len(self.ids(query)) for query in negative)
        metrics = {
            "precision_at_3": relevant_found / (3 * len(positives)),
            "positive_noise": noise,
            "negative_hits": negative_hits,
            "empty_positive_queries": false_negative_queries,
        }
        return metrics

    def test_labelled_positive_and_negative_retrieval(self):
        metrics = self.evaluate()
        self.assertEqual(metrics, {
            "precision_at_3": 1.0,
            "positive_noise": 0,
            "negative_hits": 0,
            "empty_positive_queries": 0,
        })

    def test_single_distinct_term_remains_eligible(self):
        self.assertIn(self.record_ids["dessert"], self.ids("ice"))
        # Repeated words collapse to one distinct query term.
        self.assertEqual(self.ids("ice ice"), self.ids("ice"))

    def test_variant_spelling_and_plural_match_both_directions(self):
        self.assertEqual(set(self.ids("favourite colours")), set(self.ids("favorite color")))


class NegationRankingTests(V2Base):
    """Opposite decisions must not be treated as morphological variants."""

    def test_repo_decision_rank_one(self):
        # Recreate the isolated repo-derived paired benchmark (no owner data).
        records = [
            "Unbound serve returns LEDGER_UNBOUND; no implicit network bridge or binding creation.",
            "Remote probing requires explicit remote flag, bearer token and explicit URL.",
            "A bound serve uses local stdio with owner-only permissions.",
            "Explicit remote bridge uses token and configured endpoint.",
            "An unbound access check makes no network call, despite token or URL.",
            "HTTP serve listens only on loopback and requires bearer authorization.",
            "Do not expose permission errors containing raw database paths.",
            "After release compare SHA256 of database and binding before queries.",
            "Labelled positive and negative retrieval evaluation uses a disposable copy.",
            "Report precision at three and irrelevant hits, not HTTP status alone.",
            "A local binding requires directory mode 0700 and file mode 0600.",
            "On lookup use one find call; save only shared useful outcomes.",
            "No unallowlisted test skips are accepted by the strict runner.",
            "Shell helper uses system Python 3.9 and standard library under stripped PATH.",
            "Server and manifests share the exact release version.",
            "Never push directly to GitHub mirror; Origin is authoritative.",
        ]
        ids = [self.legacy(text) for text in records]
        correct = sum(self.ids("unbound serve")[:1] == [ids[0]] for _ in range(5))
        self.assertEqual(correct, 5, f"rank-1: {correct}/5")
        self.assertEqual(self.ids("bound serve")[:1], [ids[2]])

    def test_negated_and_positive_pairs_do_not_cross_match(self):
        cases = [
            ("unauthorized", "authorized", "request"),
            ("unbound", "bound", "connection"),
            ("nonblocking", "blocking", "queue"),
        ]
        for negative, positive, noun in cases:
            neg_id = self.legacy(f"{negative} {noun} has a separate policy")
            pos_id = self.legacy(f"{positive} {noun} has a separate policy")
            for term, wanted, opposite in (
                (negative, neg_id, pos_id), (positive, pos_id, neg_id),
            ):
                with self.subTest(term=term, noun=noun):
                    hits = self.ids(f"{term} {noun}")
                    self.assertEqual(hits[:1], [wanted])
                    self.assertNotIn(opposite, hits)

    def test_hyphenated_negation_matches_closed_form_not_opposite(self):
        for prefix, word, noun in (("un", "bound", "transport"),
                                   ("non", "blocking", "worker")):
            neg_id = self.legacy(f"{prefix}-{word} {noun} has a separate policy")
            pos_id = self.legacy(f"{word} {noun} has a separate policy")
            for spelling in (prefix + "-" + word, prefix + word):
                with self.subTest(spelling=spelling):
                    hits = self.ids(f"{spelling} {noun}")
                    self.assertEqual(hits[:1], [neg_id])
                    self.assertNotIn(pos_id, hits)
            self.assertEqual(self.ids(f"{word} {noun}")[:1], [pos_id])
            self.assertNotIn(neg_id, self.ids(f"{word} {noun}"))


if __name__ == "__main__":
    unittest.main()
