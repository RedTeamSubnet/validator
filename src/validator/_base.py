import threading
import time

import bittensor as bt
from .config.main_config import MainConfig
from .config.validator_config import ValidatorMainConfig
from .core_api import CoreApiClient
from .logger import logger, setup_logging, start_sending

_HEARTBEAT_INTERVAL = 60.0


class BaseValidator:
    """Minimal synchronous runtime for a weight-setting validator."""

    def __init__(self) -> None:
        self.config: MainConfig = MainConfig()
        self.validator_config = ValidatorMainConfig()
        self.should_exit = False
        self._stop_event = threading.Event()

        self.setup_logging()
        self.setup_bittensor_objects()

    def setup_logging(self) -> None:
        setup_logging(self.config.BITTENSOR.LOGGING_LEVEL)
        logger.info(
            f"Running validator for subnet {self.config.BITTENSOR.SUBNET_NETUID} "
            f"on network {self.config.BITTENSOR.SUBTENSOR_NETWORK}"
        )

    def setup_bittensor_objects(self) -> None:
        self.wallet = bt.Wallet(
            name=self.validator_config.WALLET_NAME,
            hotkey=self.validator_config.HOTKEY_NAME,
            path=self.validator_config.WALLETS_DIR,
        )
        # Before the chain connection, so that its failures are reported too.
        if self.validator_config.LOG_SHIPPING_ENABLED:
            start_sending(
                CoreApiClient(
                    base_url=str(self.config.CORE_API_URL), hotkey=self.wallet.hotkey
                )
            )
        self.subtensor = bt.Subtensor(network=self.config.BITTENSOR.SUBTENSOR_NETWORK)
        self._fetch_metagraph()
        self._refresh_uid()

    def run(self) -> None:
        """Run one weight-setting cycle immediately, then once per epoch."""
        logger.info("Starting validator weight loop")
        try:
            while not self.should_exit:
                try:
                    self.run_cycle()
                except Exception:
                    logger.exception("Validator cycle failed")
                if self._wait_for_next_cycle():
                    break
        except KeyboardInterrupt:
            logger.info("Keyboard interrupt detected")
        finally:
            self.stop()
            logger.info("Validator stopped")

    def _wait_for_next_cycle(self) -> bool:
        """Wait one epoch with a heartbeat every minute. True means: stop."""
        deadline = time.monotonic() + self.config.EPOCH_LENGTH
        while (remaining := deadline - time.monotonic()) > 0:
            logger.info(f"[HEARTBEAT] Next cycle in {remaining:.0f}s")
            if self._stop_event.wait(min(_HEARTBEAT_INTERVAL, remaining)):
                return True
        return self._stop_event.is_set()

    def run_cycle(self) -> None:
        self.resync_metagraph()
        self.set_weights()

    def stop(self) -> None:
        self.should_exit = True
        self._stop_event.set()

    def _fetch_metagraph(self) -> None:
        metagraph = self.subtensor.subnets.metagraph(
            netuid=self.config.BITTENSOR.SUBNET_NETUID
        )
        if metagraph is None:
            raise RuntimeError(
                f"Subnet {self.config.BITTENSOR.SUBNET_NETUID} does not exist"
            )
        self.metagraph = metagraph

    def resync_metagraph(self) -> None:
        self._fetch_metagraph()
        self._refresh_uid()
        logger.info(
            f"Synced metagraph at block {self.metagraph.block}; "
            f"validator uid: {self.uid}"
        )

    def _refresh_uid(self) -> None:
        hotkey = self.wallet.hotkey.ss58_address
        if hotkey not in self.metagraph.hotkeys:
            raise RuntimeError(
                f"Validator hotkey {hotkey} is not registered on subnet "
                f"{self.config.BITTENSOR.SUBNET_NETUID}"
            )
        self.uid = self.metagraph.hotkeys.index(hotkey)

    def set_weights(self) -> None:
        raise NotImplementedError
