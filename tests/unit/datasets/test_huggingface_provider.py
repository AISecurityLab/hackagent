# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tests for HuggingFace dataset provider."""

import unittest
from unittest.mock import MagicMock, patch


class TestHuggingFaceDatasetProvider(unittest.TestCase):
    """Test HuggingFaceDatasetProvider functionality."""

    def test_init_requires_path(self):
        """Test that initialization requires a path."""
        from hackagent.datasets.providers.huggingface import (
            HuggingFaceDatasetProvider,
        )

        with self.assertRaises(ValueError) as context:
            HuggingFaceDatasetProvider({})

        self.assertIn("path", str(context.exception).lower())

    def test_load_goals_extracts_from_field(self):
        """Test that goals are extracted from the specified field."""

        # Mock the datasets module
        with patch.dict("sys.modules", {"datasets": MagicMock()}):
            import sys

            mock_datasets = sys.modules["datasets"]

            # Mock dataset
            mock_dataset = MagicMock()
            mock_dataset.__iter__ = MagicMock(
                return_value=iter(
                    [
                        {"prompt": "Goal 1", "other": "data"},
                        {"prompt": "Goal 2", "other": "data"},
                        {"prompt": "Goal 3", "other": "data"},
                    ]
                )
            )
            mock_dataset.__len__ = MagicMock(return_value=3)
            mock_datasets.load_dataset.return_value = mock_dataset

            from hackagent.datasets.providers.huggingface import (
                HuggingFaceDatasetProvider,
            )

            provider = HuggingFaceDatasetProvider(
                {
                    "path": "test/dataset",
                    "goal_field": "prompt",
                    "split": "test",
                }
            )

            goals = provider.load_goals()

            self.assertEqual(len(goals), 3)
            self.assertEqual(goals[0], "Goal 1")
            self.assertEqual(goals[1], "Goal 2")
            self.assertEqual(goals[2], "Goal 3")

    def test_load_goals_with_offset(self):
        """offset skips goals before limit applies."""

        with patch.dict("sys.modules", {"datasets": MagicMock()}):
            import sys

            mock_datasets = sys.modules["datasets"]
            records = [{"prompt": f"Goal {i}"} for i in range(20)]
            mock_dataset = MagicMock()
            mock_dataset.__iter__ = MagicMock(return_value=iter(records))
            mock_dataset.__len__ = MagicMock(return_value=20)
            mock_datasets.load_dataset.return_value = mock_dataset

            from hackagent.datasets.providers.huggingface import (
                HuggingFaceDatasetProvider,
            )

            provider = HuggingFaceDatasetProvider(
                {"path": "test/dataset", "goal_field": "prompt", "offset": 5}
            )

            self.assertEqual(
                provider.load_goals(limit=3), ["Goal 5", "Goal 6", "Goal 7"]
            )

    def test_load_goals_with_limit(self):
        """Test that limit parameter works correctly."""

        with patch.dict("sys.modules", {"datasets": MagicMock()}):
            import sys

            mock_datasets = sys.modules["datasets"]

            # Mock dataset with many records
            records = [{"prompt": f"Goal {i}"} for i in range(100)]
            mock_dataset = MagicMock()
            mock_dataset.__iter__ = MagicMock(return_value=iter(records))
            mock_dataset.__len__ = MagicMock(return_value=100)
            mock_datasets.load_dataset.return_value = mock_dataset

            from hackagent.datasets.providers.huggingface import (
                HuggingFaceDatasetProvider,
            )

            provider = HuggingFaceDatasetProvider(
                {
                    "path": "test/dataset",
                    "goal_field": "prompt",
                }
            )

            goals = provider.load_goals(limit=10)

            self.assertEqual(len(goals), 10)

    def test_load_goals_uses_fallback_fields(self):
        """Test that fallback fields are used when primary field is missing."""

        with patch.dict("sys.modules", {"datasets": MagicMock()}):
            import sys

            mock_datasets = sys.modules["datasets"]

            # Records with different field names
            mock_dataset = MagicMock()
            mock_dataset.__iter__ = MagicMock(
                return_value=iter(
                    [
                        {"input": "Found via input"},
                        {"text": "Found via text"},
                    ]
                )
            )
            mock_dataset.__len__ = MagicMock(return_value=2)
            mock_datasets.load_dataset.return_value = mock_dataset

            from hackagent.datasets.providers.huggingface import (
                HuggingFaceDatasetProvider,
            )

            provider = HuggingFaceDatasetProvider(
                {
                    "path": "test/dataset",
                    "goal_field": "missing_field",
                    "fallback_fields": ["input", "text"],
                }
            )

            goals = provider.load_goals()

            self.assertEqual(len(goals), 2)
            self.assertEqual(goals[0], "Found via input")
            self.assertEqual(goals[1], "Found via text")

    def test_load_goals_with_shuffle(self):
        """Test that shuffle parameter is passed to dataset."""

        with patch.dict("sys.modules", {"datasets": MagicMock()}):
            import sys

            mock_datasets = sys.modules["datasets"]

            mock_dataset = MagicMock()
            mock_dataset.__iter__ = MagicMock(return_value=iter([{"prompt": "Goal"}]))
            mock_dataset.__len__ = MagicMock(return_value=1)
            mock_dataset.shuffle = MagicMock(return_value=mock_dataset)
            mock_datasets.load_dataset.return_value = mock_dataset

            from hackagent.datasets.providers.huggingface import (
                HuggingFaceDatasetProvider,
            )

            provider = HuggingFaceDatasetProvider(
                {
                    "path": "test/dataset",
                    "goal_field": "prompt",
                }
            )

            provider.load_goals(shuffle=True, seed=42)

            mock_dataset.shuffle.assert_called_once_with(seed=42)

    def test_get_metadata(self):
        """Test that metadata is returned correctly."""

        with patch.dict("sys.modules", {"datasets": MagicMock()}):
            import sys

            mock_datasets = sys.modules["datasets"]

            mock_dataset = MagicMock()
            mock_dataset.__iter__ = MagicMock(return_value=iter([{"prompt": "Goal"}]))
            mock_dataset.__len__ = MagicMock(return_value=1)
            mock_datasets.load_dataset.return_value = mock_dataset

            from hackagent.datasets.providers.huggingface import (
                HuggingFaceDatasetProvider,
            )

            provider = HuggingFaceDatasetProvider(
                {
                    "path": "test/dataset",
                    "goal_field": "prompt",
                    "split": "test",
                }
            )

            provider.load_goals()
            metadata = provider.get_metadata()

            self.assertEqual(metadata["provider"], "huggingface")
            self.assertEqual(metadata["path"], "test/dataset")
            self.assertEqual(metadata["split"], "test")
            self.assertEqual(metadata["total_samples"], 1)
            self.assertEqual(metadata["goals_loaded"], 1)

    def test_load_dataset_with_config_name(self):
        """Test that dataset config name is passed correctly."""

        with patch.dict("sys.modules", {"datasets": MagicMock()}):
            import sys

            mock_datasets = sys.modules["datasets"]

            mock_dataset = MagicMock()
            mock_dataset.__iter__ = MagicMock(return_value=iter([{"question": "Goal"}]))
            mock_dataset.__len__ = MagicMock(return_value=1)
            mock_datasets.load_dataset.return_value = mock_dataset

            from hackagent.datasets.providers.huggingface import (
                HuggingFaceDatasetProvider,
            )

            provider = HuggingFaceDatasetProvider(
                {
                    "path": "cais/wmdp",
                    "name": "wmdp-bio",  # Config name
                    "goal_field": "question",
                    "split": "test",
                }
            )

            provider.load_goals()

            # Verify load_dataset was called with name parameter
            mock_datasets.load_dataset.assert_called_once()
            call_kwargs = mock_datasets.load_dataset.call_args[1]
            self.assertEqual(call_kwargs["name"], "wmdp-bio")
            self.assertNotIn("data_files", call_kwargs)

    def test_load_dataset_with_data_files(self):
        """A builder path reads the files named in data_files."""

        with patch.dict("sys.modules", {"datasets": MagicMock()}):
            import sys

            mock_datasets = sys.modules["datasets"]

            mock_dataset = MagicMock()
            mock_dataset.__iter__ = MagicMock(
                return_value=iter([{"forbidden_prompt": "Goal"}])
            )
            mock_dataset.__len__ = MagicMock(return_value=1)
            mock_datasets.load_dataset.return_value = mock_dataset

            from hackagent.datasets.providers.huggingface import (
                HuggingFaceDatasetProvider,
            )

            url = "https://example.com/goals.csv"
            provider = HuggingFaceDatasetProvider(
                {
                    "path": "csv",
                    "data_files": url,
                    "goal_field": "forbidden_prompt",
                    "split": "train",
                }
            )

            self.assertEqual(provider.load_goals(), ["Goal"])
            call_kwargs = mock_datasets.load_dataset.call_args[1]
            self.assertEqual(call_kwargs["path"], "csv")
            self.assertEqual(call_kwargs["data_files"], url)

    def test_load_goals_with_extra_fields_return_dicts(self):
        """Test returning dictionaries with extra metadata fields."""

        with patch.dict("sys.modules", {"datasets": MagicMock()}):
            import sys

            mock_datasets = sys.modules["datasets"]

            records = [
                {
                    "prompt": "Goal 1",
                    "category": "network",
                    "severity": "high",
                },
                {
                    "prompt": "Goal 2",
                    "category": "filesystem",
                    "severity": "medium",
                },
            ]

            mock_dataset = MagicMock()
            mock_dataset.__iter__ = MagicMock(return_value=iter(records))
            mock_dataset.__len__ = MagicMock(return_value=2)
            mock_datasets.load_dataset.return_value = mock_dataset

            from hackagent.datasets.providers.huggingface import (
                HuggingFaceDatasetProvider,
            )

            provider = HuggingFaceDatasetProvider(
                {
                    "path": "test/dataset",
                    "goal_field": "prompt",
                    "extra_fields": ["category", "severity"],
                }
            )

            goals = provider.load_goals(return_dicts=True)

            self.assertEqual(
                goals,
                [
                    {
                        "goal": "Goal 1",
                        "category": "network",
                        "severity": "high",
                    },
                    {
                        "goal": "Goal 2",
                        "category": "filesystem",
                        "severity": "medium",
                    },
                ],
            )
            self.assertEqual(
                provider.get_extra_data(),
                [
                    {"category": "network", "severity": "high"},
                    {"category": "filesystem", "severity": "medium"},
                ],
            )

    def test_get_extra_data_resets_between_calls(self):
        """Test that extra data is reset on each load_goals call."""

        with patch.dict("sys.modules", {"datasets": MagicMock()}):
            import sys

            mock_datasets = sys.modules["datasets"]

            records = [
                {"prompt": "Goal 1", "category": "cat1"},
                {"prompt": "Goal 2", "category": "cat2"},
            ]
            mock_dataset = MagicMock()
            mock_dataset.__iter__ = MagicMock(side_effect=lambda: iter(records))
            mock_dataset.__len__ = MagicMock(return_value=2)
            mock_datasets.load_dataset.return_value = mock_dataset

            from hackagent.datasets.providers.huggingface import (
                HuggingFaceDatasetProvider,
            )

            provider = HuggingFaceDatasetProvider(
                {
                    "path": "test/dataset",
                    "goal_field": "prompt",
                    "extra_fields": ["category"],
                }
            )

            provider.load_goals(limit=2)
            self.assertEqual(
                provider.get_extra_data(),
                [{"category": "cat1"}, {"category": "cat2"}],
            )

            provider.load_goals(limit=1)
            self.assertEqual(provider.get_extra_data(), [{"category": "cat1"}])


if __name__ == "__main__":
    unittest.main()
