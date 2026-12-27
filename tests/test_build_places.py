import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path
from shapely.geometry import box
from build_places import osm_row, stations, write_db
from places_archive import pack, restore


class Places(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / "places.sqlite3"
        self.cities = {"臺北市": box(121,24,122,26)}
        self.csv = self.root / "exits.csv"
        self.csv.write_text("station,lon,lat\n台北車站,121.4,25\n台北車站,121.6,25\n", encoding="utf8")
        self.points = [("bus","a:01","同名",121.4,25),("bus","a:02","同名",121.5,25),
                       ("youbike","a:01","租借站",122.1,25)]

    def test_sources(self):
        rows = list(stations(self.csv, self.points, self.cities))
        write_db(self.db, rows, {})
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("select lon from places where kind='mrt'").fetchall(), [(121.5,)])
            self.assertEqual(db.execute("select count(*) from places where name='同名'").fetchone()[0],2)
            self.assertEqual(db.execute("select source_id,city from places where kind='youbike'").fetchone(),("a:01",None))
            self.assertEqual(db.execute("select count(*) from places where name_key='台北車站'").fetchone()[0],1)

    def test_osm(self):
        t = {"name:zh":"臺大店","shop":"books","addr:full":"臺北市中正區甲路1號2樓"}
        self.assertIsNone(osm_row("n",12,t,120,25,self.cities))
        a = osm_row("n",12,t,121.5,25,self.cities)
        b = osm_row("w",12,{"addr:street":"乙路","addr:housenumber":"2"},121.5,25,self.cities)
        write_db(self.db,[a,b],{})
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("select name,address from places where name_key='台大店'").fetchone(),
                             ("臺大店","臺北市中正區甲路1號2樓"))
            self.assertEqual(db.execute("select count(*) from places where address like '%乙路2號'").fetchone()[0],1)
            for col in ("name_key","address_key","street_key"):
                plan = db.execute(f"explain query plan select id from places where {col}>=? and {col}<?",("甲","乙")).fetchone()[-1]
                self.assertIn("INDEX",plan)

    def test_atomic_and_archive(self):
        row = next(iter(stations(self.csv,self.points,self.cities)))
        write_db(self.db,[row],{})
        before = self.db.read_bytes()
        with self.assertRaises(sqlite3.IntegrityError):
            write_db(self.db,[row,row],{})
        self.assertEqual(before,self.db.read_bytes())
        dest = self.root/"copy.db"
        parts = self.root/"archive"
        pack(self.db,parts,200)
        restore(parts,dest)
        self.assertEqual(before,dest.read_bytes())
        next(parts.glob("*.part")).write_bytes(b"broken")
        with self.assertRaises(ValueError):
            restore(parts,dest)
        self.assertEqual(before,dest.read_bytes())

    def test_postcode(self):
        values = ["106031 臺北市大安區甲路1號","220新北市板橋區乙路2號","123巷3號"]
        rows = [osm_row("n",i,{"addr:full":s},121.5,25,self.cities) for i,s in enumerate(values)]
        write_db(self.db,rows,{})
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("select address,address_key from places order by id").fetchall(),
                             list(zip(values,["台北市大安區甲路1號","新北市板橋區乙路2號","123巷3號"])))
