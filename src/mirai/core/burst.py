"""Rafales de gestes sur le thread principal, pour un worker qui en fait des milliers.

`MainThreadDispatcher.call` convient à un geste de temps en temps : chacun
attend le prochain réveil de la boucle d'événements. Une synchro en enchaîne
des dizaines de milliers entre deux lectures du réseau ; un par réveil, elle
durerait des heures.

`Burst` ne réveille la boucle qu'une fois par rafale. Le premier geste poste
un serveur sur le thread principal ; le serveur exécute les gestes à mesure
que le worker les dépose, rend la main à la boucle quand il n'en vient plus
(le worker attend le réseau), et la lui rend aussi à intervalles réguliers
pendant une longue rafale, pour que la fenêtre se repeigne et qu'un clic sur
« Arrêter » soit entendu.
"""

import queue
import threading
import time


class BurstTimeout(RuntimeError):
    """Le thread principal n'a pas pris le geste dans le délai imparti."""


class BurstClosed(RuntimeError):
    """Le thread principal ne prend plus de geste."""


class _Gesture:
    def __init__(self, fn):
        self.fn = fn
        self.done = threading.Event()
        self.result = None
        self.error = None
        self._state = threading.Lock()
        self._taken = False

    def take(self):
        """Vrai pour le premier qui le demande : le serveur qui l'exécute, ou le
        worker qui renonce. Un geste abandonné ne s'exécute jamais après coup."""
        with self._state:
            if self._taken:
                return False
            self._taken = True
            return True


class Burst:
    """`burst(fn)` exécute `fn` sur le thread principal et rend son résultat.

    `post(task)` planifie une tâche sur le thread principal sans attendre, et
    rend faux si elle est refusée (`MainThreadDispatcher.post`). Il n'est jamais
    appelé depuis le thread principal.
    """

    def __init__(self, post, *, timeout=120.0, idle=0.03, turn=0.15, clock=time.monotonic):
        self._post = post
        self._timeout = timeout
        self._idle = idle          # attente du geste suivant avant de rendre la main
        self._turn = turn          # durée d'un tour avant de laisser passer la boucle
        self._clock = clock
        self._gestures = queue.Queue()
        self._lock = threading.Lock()
        self._serving = False

    def __call__(self, fn):
        gesture = _Gesture(fn)
        with self._lock:
            self._gestures.put(gesture)
            start = not self._serving
            self._serving = True
        if start and not self._post(self._serve):
            with self._lock:
                self._serving = False
            gesture.take()
            raise BurstClosed("le thread principal ne prend plus de geste")
        if not gesture.done.wait(self._timeout) and gesture.take():
            raise BurstTimeout("le thread principal est retenu")
        gesture.done.wait()
        if gesture.error is not None:
            raise gesture.error
        return gesture.result

    def _serve(self):
        """Un tour de service, sur le thread principal."""
        started = self._clock()
        while True:
            try:
                gesture = self._gestures.get(timeout=self._idle)
            except queue.Empty:
                with self._lock:
                    if self._gestures.empty():
                        self._serving = False
                        return
                continue
            if gesture.take():
                try:
                    gesture.result = gesture.fn()
                except BaseException as error:  # rendu au worker, qui décide
                    gesture.error = error
                gesture.done.set()
            if self._clock() - started > self._turn:
                # Rendre la main à la boucle d'événements : elle repeint et écoute les clics.
                threading.Thread(target=self._resume, name="mirai-rafale", daemon=True).start()
                return

    def _resume(self):
        """Reposte le serveur. Depuis un autre thread que le principal : posté de
        là, il s'exécuterait sur-le-champ, sans que la boucle ait eu son tour."""
        if not self._post(self._serve):
            with self._lock:
                self._serving = False
