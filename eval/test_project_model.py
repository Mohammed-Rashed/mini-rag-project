import unittest
from unittest.mock import AsyncMock, Mock, patch

from bson import ObjectId

from models.ProjectModel import ProjectModel
from models.db_schemes import Project


class ProjectModelTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.collection = Mock()
        with patch("models.BaseDataModel.get_settings"):
            self.model = ProjectModel(db_client={"projects": self.collection})

    async def test_create_project_serializes_mongo_id_only_when_supplied(self):
        self.collection.insert_one = AsyncMock()
        result = await self.model.create_project(Project(project_id="First"))
        self.collection.insert_one.assert_awaited_once_with({"project_id": "First"})
        self.assertIs(result, self.collection.insert_one.return_value)

        record = {"_id": ObjectId(), "project_id": "Second"}
        await self.model.create_project(Project(**record))
        self.collection.insert_one.assert_awaited_with(record)

    async def test_pagination_requires_positive_integers(self):
        for page, size in [(0, 10), (-1, 10), (1, 0), (1, -1), (1.5, 2), (1, True)]:
            with self.subTest(page=page, size=size), self.assertRaises(ValueError):
                await self.model.get_all_projects(page, size)
        self.collection.count_documents.assert_not_called()

    async def test_lookup_only_reads(self):
        record = {"_id": ObjectId(), "project_id": "Known"}
        self.collection.find_one = AsyncMock(side_effect=[None, record])
        self.assertIsNone(await self.model.get_project_by_id("Missing"))
        self.collection.find_one.assert_awaited_once_with({"project_id": "Missing"})
        self.assertEqual(await self.model.get_project_by_id("Known"), Project(**record))
        self.collection.find_one.assert_awaited_with({"project_id": "Known"})
        self.collection.insert_one.assert_not_called()
        self.collection.find_one_and_update.assert_not_called()
