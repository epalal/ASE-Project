"""The background retry of pending rewards. A reward that could not be delivered
(the Monster Service was down) is sent again every few seconds, so it does not
wait for the player's next encounter. Retrying is safe because the Monster Service
rewards each encounter only once."""

import threading

from .encounters import retry_pending_rewards


class RewardRetry:
    """A daemon thread, so it never keeps the container from stopping."""

    def __init__(self, app, every_seconds):
        self._app = app
        self._every_seconds = every_seconds
        self._stopped = threading.Event()
        self._thread = threading.Thread(target=self._run, name="reward-retry", daemon=True)

    def start(self):
        self._thread.start()
        return self

    def stop(self):
        self._stopped.set()
        self._thread.join(timeout=5)

    def _run(self):
        # The first round comes one interval after the start, so it does not
        # compete with creating the tables and the challenges.
        while not self._stopped.wait(self._every_seconds):
            try:
                handled = retry_pending_rewards(self._app)
            except Exception as exc:  # one bad round (database restarting...) must not end the retries
                self._app.logger.warning(
                    "Reward retry: a round failed (%s), trying again in %s seconds",
                    type(exc).__name__,
                    self._every_seconds,
                )
                continue
            self._log(handled)

    def _log(self, handled):
        """Numbers only: the log never holds player IDs."""
        if not handled:
            return
        log = self._app.logger.warning if handled["pending"] else self._app.logger.info
        log(
            "Reward retry: %d delivered, %d still pending, %d refused",
            handled["applied"],
            handled["pending"],
            handled["failed"],
        )
