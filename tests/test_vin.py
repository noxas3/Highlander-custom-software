"""VIN: which car and engine, and asking for transmission temp the right way first."""

from hamish.obd.pids import TRANS_TEMP, TRANS_TEMP_21
from hamish.obd.vin import VinInfo, engine_from_nhtsa, maker, model_year


def test_year_and_maker_from_the_vin():
    assert model_year("5TDJZRFH0KS123456") == 2019
    assert maker("5TDJZRFH0KS123456").startswith("Toyota")
    assert model_year("short") is None


async def test_engine_is_looked_up_once_and_saved(tmp_path):
    calls = []

    async def fetch(url):
        calls.append(url)
        return {"Results": [{"EngineCylinders": "6", "DisplacementL": "3.5"}]}

    info = VinInfo(tmp_path / "vin.json")
    assert await info.look_up("5TDJZRFH0KS123456", fetch) == "v6"
    assert await VinInfo(tmp_path / "vin.json").look_up("5TDJZRFH0KS123456", fetch) == "v6"
    assert len(calls) == 1


async def test_no_internet_is_fine(tmp_path):
    async def fetch(url):
        raise OSError("no network")

    assert await VinInfo(tmp_path / "vin.json").look_up("5TDJZRFH0KS123456", fetch) == ""
    assert engine_from_nhtsa({"Results": [{"EngineCylinders": ""}]}) == ""


def test_four_cylinder_asks_the_older_way_first():
    from tests.test_obd_read_path import make_service
    service, _, _ = make_service()
    service._engine = "4cyl"
    assert service._routes(TRANS_TEMP)[0][0] is TRANS_TEMP_21
    service._engine = "v6"
    assert service._routes(TRANS_TEMP)[0][0] is TRANS_TEMP
