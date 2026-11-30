"""Client tests against a fake kettle on localhost. Never touches the real device."""

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from fellow_ekg import EKGClient, EKGCommandError, EKGConnectionError, EKGStateError

class FakeKettle:
    """Simulates the firmware's state machine for power and dial commands."""

    STEPS_F = [*range(105, 210, 5), 212]

    def __init__(self) -> None:
        self.mode = "S_Off"
        self.setpoint_f = 205

    def state_lines(self) -> list[str]:
        target_c = (self.setpoint_f - 32) * 5 / 9
        return [
            "scrname=wnd",
            f"mode={self.mode}",
            "tempr=26.5 C",
            "temprB=100.000000 C",
            f"temprT={target_c:.6f} C",
            f"temps={self.setpoint_f} F",
            "units=0",
        ]

    def run(self, cmd: str) -> list[str] | None:
        if cmd == "state":
            return self.state_lines()
        if cmd == "2" and self.mode != "S_Standby":
            self.mode = "S_Heat" if self.mode == "S_Off" else "S_Off"
            return []
        if cmd in ("left", "right"):
            if self.mode.startswith(("S_Heat", "S_Hold")):  # ignored while off
                i = self.STEPS_F.index(self.setpoint_f) + (1 if cmd == "right" else -1)
                self.setpoint_f = self.STEPS_F[max(0, min(i, len(self.STEPS_F) - 1))]
            return []
        if cmd in ("1", "heaton", "heatoff"):
            return []
        return None


@pytest.fixture
async def kettle(monkeypatch):
    monkeypatch.setattr("fellow_ekg.client.POLL_INTERVAL", 0.01)
    monkeypatch.setattr("fellow_ekg.client.CHANGE_TIMEOUT", 0.2)
    monkeypatch.setattr("fellow_ekg.client.DIAL_TIMEOUT", 0.05)
    fake = FakeKettle()
    received: list[str] = []

    async def cli(request: web.Request) -> web.Response:
        cmd = request.query.get("cmd", "")
        received.append(cmd)
        body = f"<form></form>I (1) Cli: cmd len {len(cmd)}: '{cmd}'\n"
        output = fake.run(cmd)
        if output is not None:
            body += "I (2) Main: unrelated log line\n"
            body += "".join(f"{line}\n" for line in output)
            body += f"I (3) Cli: command '{cmd}' ret 0\n"
        else:
            body += f"I (2) Cli: cannot find command '{cmd}'\n"
        return web.Response(text=body, content_type="text/html")

    async def root(request: web.Request) -> web.Response:
        return web.Response(text="<h1>EKG</h1>Current version: 1.2.5CL CLI<br>", content_type="text/html")

    app = web.Application()
    app.router.add_get("/cli", cli)
    app.router.add_get("/", root)
    server = TestServer(app)
    await server.start_server()
    client = EKGClient(server.host, port=server.port)
    yield client, received, fake
    await client.close()
    await server.close()


async def test_reads(kettle):
    client, received, _ = kettle
    assert (await client.get_firmware_info()).version == "1.2.5CL CLI"
    assert await client.get_temperature() == 26.5
    assert (await client.get_state()).mode == "S_Off"
    assert received == ["state", "state"]


async def test_turn_on_and_off(kettle):
    client, received, fake = kettle
    state = await client.turn_on()
    assert state.is_on and fake.mode == "S_Heat"
    assert received.count("2") == 1
    await client.turn_on()  # already on: no press
    assert received.count("2") == 1
    state = await client.turn_off()
    assert state.is_on is False and received.count("2") == 2
    assert "heaton" not in received


async def test_turn_on_off_base(kettle):
    client, received, fake = kettle
    fake.mode = "S_Standby"
    with pytest.raises(EKGStateError):
        await client.turn_on()
    assert "2" not in received


async def test_power_press_ignored(kettle, monkeypatch):
    client, _, fake = kettle
    monkeypatch.setattr(fake, "run", lambda cmd: fake.state_lines() if cmd == "state" else [])
    with pytest.raises(EKGStateError):
        await client.turn_on()


@pytest.mark.parametrize(
    ("target_c", "expected_f"),
    [(93.33, 200), (90.0, 195), (100.0, 212), (98.5, 212), (97.5, 205), (120.0, 212), (10.0, 105)],
)
async def test_set_target_temperature(kettle, target_c, expected_f):
    client, _, fake = kettle
    fake.mode = "S_Heat"
    state = await client.set_target_temperature(target_c)
    assert fake.setpoint_f == expected_f
    assert state.display_setpoint == (expected_f, "F")


async def test_set_target_requires_on(kettle):
    client, received, _ = kettle
    with pytest.raises(EKGStateError):
        await client.set_target_temperature(90)
    assert "left" not in received


async def test_unknown_command(kettle):
    client, _, _ = kettle
    with pytest.raises(EKGCommandError):
        await client.command("bogus")


async def test_unreachable():
    async with EKGClient("127.0.0.1", port=1, timeout=1) as client:
        with pytest.raises(EKGConnectionError):
            await client.get_temperature()
