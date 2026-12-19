import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import p2f_route as route


class RouteTest(unittest.TestCase):
    def test_passive_order(self):
        graph = {k: dict(node_type="小天赋", ascendancy="", name="Block", neighbors=[str(int(k)-1)])
                 for k in ("2", "3", "4")}
        tree = dict(node_ids=["1", "3"], weapon_set_nodes={"2": ["3"]})
        self.assertEqual(list(route.trace(graph, tree, [{"id": "2"}]))[0]["parent"], "1")
        for steps in ([], ["4"], ["3"], ["2", "2"], ["1"]):
            with self.assertRaises(ValueError):
                list(route.trace(graph, tree, [{"id": k} for k in steps]))
        graph["2"]["name"] = "Attribute(能力)"
        with self.assertRaises(ValueError):
            list(route.trace(graph, tree, [{"id": "2"}]))

    def test_publication(self):
        with tempfile.TemporaryDirectory() as temp:
            file = Path(temp) / "test.html"
            data = dict(name="</script><script>evil()", stats=[], skills=[], missing=0)
            with patch.object(route, "LATEST", file), patch.object(route, "payload", return_value=data):
                route.publish({}, [], [])
                text = file.read_text("utf8")
                self.assertNotIn("<script>evil()", text)
                self.assertNotIn("__ROUTE__", text)
                self.assertNotIn("__ATLAS__", text)
                with patch.object(route, "payload", side_effect=ValueError):
                    with self.assertRaises(ValueError):
                        route.publish({}, [], [])
                self.assertEqual(file.read_text("utf8"), text)
