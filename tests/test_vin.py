"""VIN / chassis classification and decoding: offline facts, vPIC (fake transport with real
responses saved in tests/fixtures/vpic), the EU stub, the cache, and suggestions."""

import datetime as dt
import json
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from apex_market_reader.apiclient import JsonApiClient
from apex_market_reader.cli import main
from apex_market_reader.enums import IdentifierType, VehicleDecodeStatus
from apex_market_reader.identifiers import check_digit, classify, offline_facts
from apex_market_reader.models import Client, Holding, VehicleDecode
from apex_market_reader.sources.http import TransportResponse
from apex_market_reader.vin import (
    CHASSIS_REASON,
    EuDecoder,
    NhtsaVpicDecoder,
    OfflineDecoder,
    apply_field,
    compare,
    decode_holdings,
    parse_vpic,
    select_for_decoding,
)

FIXTURES = Path(__file__).parent / "fixtures" / "vpic"
NOW = dt.datetime(2026, 12, 4, 8, 0, tzinfo=dt.UTC)
HONDA = "1HGCM82633A004352"  # NHTSA's own example VIN: clean decode
PORSCHE = "WP0ZZZ99ZTS392124"  # European 911: no check digit, still a real VIN
NOBODY = "AAAAAAAAAAAAAAAAA"  # valid characters, decodes to nothing


class FakeVpic:
    """Serves the saved responses by VIN; ``fail`` statuses are answered first."""

    def __init__(self, fail: list[int] | None = None) -> None:
        self.urls: list[str] = []
        self.fail = list(fail or [])

    def __call__(self, url: str, headers: Mapping[str, str], timeout: float) -> TransportResponse:
        self.urls.append(url)
        assert headers["User-Agent"].startswith("APEXMarketReader/")
        if self.fail:
            return TransportResponse(self.fail.pop(0), {}, b"", url)
        parts = urlsplit(url)
        assert parts.path.startswith("/api/vehicles/DecodeVinValues/")
        assert parse_qs(parts.query)["format"] == ["json"]
        vin = parts.path.rsplit("/", 1)[1]
        return TransportResponse(
            200, {}, (FIXTURES / f"DecodeVinValues_{vin}.json").read_bytes(), url
        )


def decoders(web: FakeVpic, eu: EuDecoder | None = None) -> list:
    client = JsonApiClient(
        base_url="https://vpic.nhtsa.dot.gov/api", transport=web, sleep=lambda s: None
    )
    return [OfflineDecoder(), NhtsaVpicDecoder(client=client, min_interval=0), eu or EuDecoder()]


def add_car(session: Session, ident: str | None, **kw) -> Holding:
    client = session.scalar(select(Client).where(Client.slug == "klant-vin"))
    if client is None:
        client = Client(slug="klant-vin", display_name="Testklant (fictitious)", fictitious=True)
        session.add(client)
    car = Holding(client=client, slug=f"car-{len(client.holdings) + 1}", **kw)
    car.set_identifier(ident)
    session.add(car)
    session.commit()
    return car


def run(session: Session, cars: list[Holding], web: FakeVpic, **kw):  # type: ignore[no-untyped-def]
    return decode_holdings(session, cars, decoders(web, kw.pop("eu", None)), now=NOW, **kw)


def rows(session: Session, car: Holding) -> dict[str, VehicleDecode]:
    return {
        r.provider: r
        for r in session.scalars(
            select(VehicleDecode)
            .where(VehicleDecode.holding_id == car.id)
            .order_by(VehicleDecode.id)
        )
    }


def test_classification_and_offline_facts() -> None:
    assert classify(" wp0zzz99-zts 392124 ") == (IdentifierType.VIN17, PORSCHE)
    assert classify("1E 1234") == (IdentifierType.CHASSIS, "1E1234")
    assert classify("WP0ZZZ99ZTS39212O")[0] == IdentifierType.CHASSIS  # O is never in a VIN
    assert classify("  ") == (IdentifierType.UNKNOWN, None)
    assert check_digit(HONDA) == "3" and HONDA[8] == "3"
    facts = offline_facts(PORSCHE)
    assert (facts.make, facts.country, facts.check_digit_ok) == ("Porsche", "Germany", False)
    assert facts.model_year_candidates == [1996, 2026]  # 'T': a hint, not a value


def test_valid_vin_decoded_cleanly_by_vpic(session: Session) -> None:
    car = add_car(session, HONDA, make="Honda", model="Accord", model_year=2003)
    web = FakeVpic()
    s = run(session, [car], web)
    assert s.http_requests == 1 and "modelyear=2003" in web.urls[0]
    vpic = rows(session, car)["vpic"]
    assert vpic.status == VehicleDecodeStatus.OK and vpic.http_status == 200
    assert vpic.decoded is not None
    assert {k: vpic.decoded[k] for k in ("make", "model", "model_year", "displacement_l")} == {
        "make": "HONDA",
        "model": "Accord",
        "model_year": 2003,
        "displacement_l": "3.0",
    }
    assert vpic.raw_response and vpic.raw_response["Results"][0]["VIN"] == HONDA
    assert [x.state for x in compare(session, car)] == ["match", "match", "match"]


def test_european_vin_failing_the_check_digit_is_still_valid(session: Session) -> None:
    car = add_car(session, PORSCHE, make="Porsche", model="911", model_year=1996)
    assert car.identifier_type == IdentifierType.VIN17  # the check digit plays no part
    run(session, [car], FakeVpic())
    found = rows(session, car)
    assert found["offline"].status == VehicleDecodeStatus.PARTIAL
    assert found["offline"].decoded["check_digit_ok"] is False  # type: ignore[index]
    vpic = found["vpic"]
    assert vpic.status == VehicleDecodeStatus.PARTIAL  # decoded, with warnings
    assert vpic.decoded["make"] == "PORSCHE" and vpic.decoded["error_codes"][0] == "1"  # type: ignore[index]
    assert vpic.error_message and "Check Digit" in vpic.error_message


def test_pre_1981_chassis_number_makes_no_request(session: Session) -> None:
    car = add_car(session, "1E 1234", make="Jaguar", model="E-Type", model_year=1965)
    web = FakeVpic()
    s = run(session, [car], web)
    assert web.urls == [] and s.http_requests == 0
    row = rows(session, car)["offline"]
    assert row.status == VehicleDecodeStatus.NOT_DECODABLE and row.error_message == CHASSIS_REASON
    assert row.identifier_type == IdentifierType.CHASSIS
    run(session, [car], web)  # cached: no second row
    assert len(session.scalars(select(VehicleDecode)).all()) == 1


def test_vpic_error_codes_and_http_errors(session: Session) -> None:
    nobody = add_car(session, NOBODY, make="Unknown", model="Unknown")
    run(session, [nobody], FakeVpic())
    vpic = rows(session, nobody)["vpic"]
    assert vpic.status == VehicleDecodeStatus.NOT_DECODABLE  # codes 1,7,12,400, no make
    assert vpic.decoded["error_codes"] == ["1", "7", "12", "400"]  # type: ignore[index]

    car = add_car(session, HONDA, make="Honda", model="Accord", model_year=2003)
    web = FakeVpic(fail=[500, 500, 500, 500])
    run(session, [car], web)
    assert len(web.urls) == 4  # first try + 3 retries
    err = rows(session, car)["vpic"]
    assert err.status == VehicleDecodeStatus.ERROR and err.http_status == 500
    assert select_for_decoding(session, all_missing=True) == [car]  # an error is retried
    web = FakeVpic()
    run(session, [car], web)
    assert len(web.urls) == 1 and rows(session, car)["vpic"].status == VehicleDecodeStatus.OK


def test_cache_means_no_second_request_even_for_another_car(session: Session) -> None:
    first = add_car(session, HONDA, make="Honda", model="Accord")
    run(session, [first], FakeVpic())
    web = FakeVpic()
    assert run(session, [first], web).count("cached") == 2 and web.urls == []
    second = add_car(session, HONDA.lower(), make="Honda", model="Accord")
    run(session, [second], web)
    assert web.urls == [] and rows(session, second)["vpic"].status == VehicleDecodeStatus.OK
    run(session, [first], web, force=True)
    assert len(web.urls) == 1


def test_eu_provider_is_disabled_without_credentials(session: Session) -> None:
    car = add_car(session, PORSCHE, make="Porsche", model="911")
    s = run(session, [car], FakeVpic(), providers=["eu"])
    assert s.http_requests == 0 and rows(session, car) == {}
    (step,) = s.steps
    assert step.action == "skipped" and "VIN_EU_API_KEY" in (step.reason or "")
    with_keys = EuDecoder(api_key="k", api_secret="s", base_url="https://eu.example.invalid")
    s = run(session, [car], FakeVpic(), providers=["eu"], eu=with_keys)
    assert s.steps[0].action == "skipped" and "not verified" in (s.steps[0].reason or "")


def test_mismatches_are_flagged_and_never_applied_automatically(session: Session) -> None:
    car = add_car(session, PORSCHE, make="Porsche", model="911 Carrera", model_year=1995)
    run(session, [car], FakeVpic())
    by_field = {x.field: x for x in compare(session, car)}
    assert by_field["make"].state == "match"  # PORSCHE == Porsche
    assert (by_field["model"].state, by_field["model"].decoded) == ("mismatch", "911")
    assert (by_field["model_year"].state, by_field["model_year"].provider) == ("mismatch", "vpic")
    session.refresh(car)
    assert (car.model, car.model_year) == ("911 Carrera", 1995)  # untouched
    apply_field(session, car, "model_year")
    assert car.model_year == 1996 and car.model == "911 Carrera"
    with pytest.raises(ValueError):
        apply_field(session, car, "variant")


def test_cli_dry_run_shows_classification_and_sends_nothing(
    session: Session, test_database_url: str, capsys
) -> None:
    add_car(session, HONDA, make="Honda", model="Accord", model_year=2003)
    add_car(session, "1E 1234", make="Jaguar", model="E-Type", model_year=1965)
    add_car(session, None, make="Lancia", model="Delta")
    url = ["--database-url", test_database_url]
    assert main([*url, "decode-vin", "--all-missing", "--dry-run", "--provider", "offline"]) == 0
    out = capsys.readouterr().out
    assert "vin17" in out and "chassis" in out and "no identifier" in out
    assert "Testklant" not in out  # cars are shown without the client's name
    assert "HTTP requests: 0" in out
    assert session.scalars(select(VehicleDecode)).all() == []
    assert main([*url, "decode-vin", "--dry-run"]) == 2


def test_client_import_classifies_the_chassis_number() -> None:
    from apex_market_reader.clients import HoldingIn, _holding

    car = _holding(HoldingIn(make="Porsche", model="911", chassis_number="WP0ZZZ99ZTS392124"), "x")
    assert (car.identifier_type, car.identifier) == (IdentifierType.VIN17, PORSCHE)
    chassis = _holding(HoldingIn(make="Jaguar", model="E-Type", identifier="1E 1234"), "y")
    assert chassis.identifier_type == IdentifierType.CHASSIS


def test_a_model_year_contradicting_position_10_is_a_conflict(session: Session) -> None:
    body = json.loads((FIXTURES / f"DecodeVinValues_{PORSCHE}.json").read_text())
    body["Results"][0]["ErrorCode"] += ",12"  # what vPIC adds when sent modelyear=1995
    body["Results"][0]["ModelYear"] = "1995"  # and it echoes the year it was given
    parsed = parse_vpic(body)
    assert parsed.decoded is not None and parsed.decoded["model_year_conflict"] is True
    car = add_car(session, PORSCHE, make="Porsche", model="911", model_year=1995)
    session.add(
        VehicleDecode(
            holding_id=car.id,
            identifier=PORSCHE,
            identifier_type=IdentifierType.VIN17,
            provider="vpic",
            requested_at=NOW,
            status=parsed.status,
            decoded=parsed.decoded,
        )
    )
    session.commit()
    year = next(x for x in compare(session, car) if x.field == "model_year")
    assert year.state == "conflict"  # not a "match", although both say 1995
    with pytest.raises(ValueError, match="conflicts"):
        apply_field(session, car, "model_year")
