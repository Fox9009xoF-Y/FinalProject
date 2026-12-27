import unittest
from place_audit import groups, fields, city_for

class Audit(unittest.TestCase):
    def test_categories(self):
        self.assertEqual(groups({"shop":"convenience","amenity":"cafe"}), {"店家"})
        self.assertEqual(groups({"shop":"vacant","amenity":"school","addr:housenumber":"1"}), {"地標","地址"})
        self.assertEqual(groups({"tourism":"attraction","addr:street":"中山路"}), {"地標","地址"})
        self.assertEqual(groups({"highway":"primary","name":"公路"}), set())

    def test_quality(self):
        self.assertFalse(fields({"brand":"便利商店","name":"  "})["名稱"])
        self.assertTrue(fields({"name:zh":"車站"})["名稱"])
        self.assertFalse(fields({"addr:housenumber":"2"})["路名門牌"])
        self.assertTrue(fields({"addr:street":"仁愛路","addr:housenumber":"2"})["路名門牌"])

    def test_geometry(self):
        from shapely.geometry import Polygon, box
        cities = {"甲":Polygon([(0,0),(3,0),(3,3),(0,3)], [[(1,1),(2,1),(2,2),(1,2)]]),"乙":box(3,0,4,3)}
        self.assertEqual(city_for(cities,0.5,0.5),"甲")
        self.assertEqual(city_for(cities,3.5,2),"乙")
        self.assertIsNone(city_for(cities,1.5,1.5))
        self.assertIsNone(city_for(cities,5,5))
