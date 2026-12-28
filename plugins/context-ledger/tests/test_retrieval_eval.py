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


if __name__ == "__main__":
    unittest.main()
