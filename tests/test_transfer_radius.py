import unittest

from backend.trip import plan


class TransferRadius(unittest.TestCase):
    def test_walk_to_second_bus_across_grid_cells(self):
        start, change, end = (121.45, 25), (121.5049, 25), (121.57, 25)
        for distance, allowed in [(1199, True), (1200, True), (1201, False)]:
            with self.subTest(distance=distance):
                board = (change[0] + distance / 100900, change[1])
                rides = [(10, "公車 A", [("起", start, 10), ("下", change, 200)]),
                         (1500, "公車 B", [("上", board, 1500), ("終", end, 1700)])]
                result = plan(start, end, [], [], [], rides)
                self.assertEqual("公車 B" in [leg["mode"] for leg in result["legs"]], allowed)
                if allowed:
                    self.assertEqual(result["seconds"], 1700)
