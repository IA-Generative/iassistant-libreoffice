"""Une fenêtre et son travail en tâche de fond : le dernier demandé conclut sur le
thread principal, les autres se taisent."""

import threading

from ..core.ui_thread import MainThreadDispatcher


class LatestTask:
    """Le temps d'une fenêtre, jusqu'à `close()`. `dispatcher` mène au thread principal
    un travail qui a besoin de lui avant d'avoir fini."""

    def __init__(self, ctx, log):
        self.dispatcher = MainThreadDispatcher(ctx, log)
        self._log = log
        self._wanted = None

    def start(self, work, conclude, broken):
        """`work(attendu)` rend le résultat que reçoit `conclude` ; `attendu()` est faux
        dès qu'il n'intéresse plus personne. Un travail qui lève conclut avec `broken`."""
        self._wanted = request = object()
        threading.Thread(target=self._run, args=(request, work, conclude, broken),
                         name="mirai-connection", daemon=True).start()

    def close(self):
        self._wanted = None
        self.dispatcher.close()

    def _run(self, request, work, conclude, broken):
        def wanted():
            return self._wanted is request

        try:
            result = work(wanted)
        except Exception as exc:
            if wanted():
                self._log(f"Connection task failed: {type(exc).__name__}: {exc}")
            result = broken
        self.dispatcher.post(lambda: wanted() and conclude(result))
