from __future__ import annotations

import asyncio
import aiohttp

from .exceptions import EKGConnectionError, EKGStateError
from .models import MODE_STARTING, EKGState, FirmwareInfo
from .parser import parse_cli_output, parse_firmware_info, parse_state

DEFAULT_TIMEOUT = 10
POLL_INTERVAL = 0.25  # seconds between state reads while waiting for a change
CHANGE_TIMEOUT = 6.0  # power button -> mode change (observed ~0.6 s)
SETTLE_TIMEOUT = 5.0  # startup takes ~3 s; the dial overlay ~2-3 s
DIAL_TIMEOUT = 1.5  # dial click -> temprT change (observed < 0.8 s)
DIAL_TOLERANCE = 1.0  # °C; one 5 °F dial step is ~2.8 °C
MAX_DIAL_STEPS = 40


class EKGClient:
    """Async client for the kettle's unauthenticated HTTP CLI.

    Pass in Home Assistant's shared ``aiohttp.ClientSession``
    (``async_get_clientsession(hass)``). If you don't, the client creates one
    and ``close()`` shuts it down.
    """

    def __init__(
        self,
        host: str,
        session: aiohttp.ClientSession | None = None,
        *,
        port: int = 80,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        self.host = host
        self._base_url = f"http://{host}:{port}"
        self._session = session
        self._owns_session = session is None
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        # The device has a single shared log buffer, so don't let commands overlap.
        self._lock = asyncio.Lock()

    async def __aenter__(self) -> EKGClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def close(self) -> None:
        if self._owns_session and self._session is not None:
            await self._session.close()
            self._session = None

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None:
            self._session = aiohttp.ClientSession()
        return self._session

    async def _get(self, path: str, params: dict[str, str] | None = None) -> str:
        try:
            async with self._get_session().get(
                f"{self._base_url}{path}", params=params, timeout=self._timeout
            ) as resp:
                resp.raise_for_status()
                return await resp.text()
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise EKGConnectionError(f"error talking to {self.host}: {err}") from err

    async def command(self, cmd: str) -> list[str]:
        """Send one CLI command and return its output lines."""
        async with self._lock:
            body = await self._get("/cli", {"cmd": cmd})
        return parse_cli_output(body, cmd)

    # -- Read-only ---------------------------------------------------------

    async def get_firmware_info(self) -> FirmwareInfo:
        """Read the status page. A cheap, side-effect-free connectivity check."""
        return parse_firmware_info(await self._get("/"))

    async def get_state(self) -> EKGState:
        """Full kettle state: mode, temperatures (°C), flags. One request."""
        return parse_state(await self.command("state"))

    async def get_temperature(self) -> float | None:
        """Current water temperature in °C.

        Read from ``state``; the ``temp`` command only reports statistics
        after ``tstprd`` has been configured, and returns zeros otherwise.
        """
        return (await self.get_state()).temperature

    # -- Controls ----------------------------------------------------------
    #
    # These simulate the kettle's physical controls (CLI ``2``, ``left``,
    # ``right``), so they go through the firmware's own state machine: the
    # kettle heats to its set temperature and holds it, the display updates,
    # and ``mode`` reflects what's happening.
    #
    # The CLI's ``heaton``/``heatoff`` are deliberately not exposed. They
    # toggle the heater pin behind the firmware's back: mode stays ``S_Off``
    # and the display stays blank while the element may be on.

    async def press_power(self) -> None:
        """Press the power button once (CLI ``2``). It toggles on/off."""
        await self.command("2")

    async def turn_on(self) -> EKGState:
        """Start heating to the kettle's set temperature (then it holds).

        No-op if already on. Raises EKGStateError if the kettle is off the
        base or in a menu.
        """
        return await self._set_power(True)

    async def turn_off(self) -> EKGState:
        """Stop heating/holding. No-op if already off."""
        return await self._set_power(False)

    async def _set_power(self, on: bool) -> EKGState:
        state = await self._settled_state()
        self._check_controllable(state)
        if state.is_on is on:
            return state
        await self.press_power()
        return await self._wait_for(lambda s: s.is_on is on, f"turn {'on' if on else 'off'}")

    async def set_target_temperature(self, celsius: float) -> EKGState:
        """Turn the dial until the kettle's target is as close as possible.

        The dial moves in display steps (5 °F, with 212 °F at the top), so
        the result is the nearest step, read back from ``temprT``. The dial
        only responds while the kettle is on; raises EKGStateError otherwise.
        """
        state = await self._settled_state()
        self._check_controllable(state)
        if state.is_on is not True:
            raise EKGStateError("the dial only works while the kettle is on")

        for _ in range(MAX_DIAL_STEPS):
            current = state.target_temperature
            if current is None:
                raise EKGStateError("kettle did not report a target temperature")
            diff = celsius - current
            if abs(diff) < DIAL_TOLERANCE:
                break
            direction = "right" if diff > 0 else "left"
            await self.command(direction)
            new = await self._wait_for_target_change(current)
            if new is None:
                break  # at the end of the range
            state = new
            after = celsius - new.target_temperature
            if after * diff < 0:  # stepped past the target
                if abs(after) > abs(diff):
                    await self.command("left" if direction == "right" else "right")
                    state = await self._wait_for_target_change(new.target_temperature) or new
                break
        return state

    # -- Helpers -------------------------------------------------------------

    @staticmethod
    def _check_controllable(state: EKGState) -> None:
        if state.off_base:
            raise EKGStateError("kettle is off its base")
        if state.mode_overlay == "menu":
            raise EKGStateError("kettle is showing its settings menu")
        if state.is_on is None:
            raise EKGStateError(f"unknown kettle mode {state.mode!r}")

    async def _settled_state(self) -> EKGState:
        """Current state, waiting out transient modes (startup, dial overlay)."""
        state = await self.get_state()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + SETTLE_TIMEOUT
        while (
            state.base_mode == MODE_STARTING or state.mode_overlay == "tset"
        ) and loop.time() < deadline:
            await asyncio.sleep(POLL_INTERVAL)
            state = await self.get_state()
        return state

    async def _wait_for(self, done, what: str) -> EKGState:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + CHANGE_TIMEOUT
        while True:
            await asyncio.sleep(POLL_INTERVAL)
            state = await self.get_state()
            if done(state):
                return state
            if loop.time() >= deadline:
                raise EKGStateError(f"kettle did not {what} (mode {state.mode!r})")

    async def _wait_for_target_change(self, previous: float) -> EKGState | None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + DIAL_TIMEOUT
        while loop.time() < deadline:
            await asyncio.sleep(POLL_INTERVAL)
            state = await self.get_state()
            if state.target_temperature is not None and state.target_temperature != previous:
                return state
        return None
