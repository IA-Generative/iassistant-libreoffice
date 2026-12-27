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

Deux contraintes de LibreOffice façonnent la reprise après un tour :

- Une tâche postée passe avant la souris et le clavier. Le worker laisse donc
  un souffle avant de reposter le serveur ; des tours enchaînés sans pause
  feraient attendre les clics jusqu'à la fin de la rafale.
- Le thread principal ne lance jamais de thread. `Thread.start()` attend que
  le nouveau thread ait démarré ; si le ramasse-miettes de Python s'y
  déclenche et libère un objet UNO, ce thread attend le verrou de LibreOffice
  que le thread principal tient : les deux s'attendent pour toujours. C'est
  donc le worker, qui attend son geste, qui reposte le serveur.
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

    def __init__(self, post, *, timeout=120.0, idle=0.03, turn=0.15, breath=0.04, poll=0.01,
                 clock=time.monotonic, sleep=time.sleep, before_yield=None):
        self._post = post
        self._timeout = timeout
        self._idle = idle          # attente du geste suivant avant de rendre la main
        self._turn = turn          # durée d'un tour avant de laisser passer la boucle
        self._breath = breath      # pause entre deux tours, laissée à la souris et au clavier
        self._poll = poll          # rythme auquel le worker regarde si un tour vient de finir
        self._clock = clock
        self._sleep = sleep
        # Appelé sur le thread principal chaque fois que le serveur rend la main à
        # la boucle : le moment de remettre l'écran dans l'état voulu avant qu'un
        # clic ou une frappe soit entendu.
        self._before_yield = before_yield or (lambda: None)
        self._gestures = queue.Queue()
        self._lock = threading.Lock()
        self._serving = False
        self._paused = False       # un tour vient de finir : au worker de reposter le serveur

    def __call__(self, fn):
        gesture = _Gesture(fn)
        with self._lock:
            self._gestures.put(gesture)
            start = not self._serving
            self._serving = True
        if start:
            self._start(gesture)
        waited = 0.0
        while True:
            if self._paused:
                self._paused = False
                self._sleep(self._breath)
                self._start(gesture)
            if gesture.done.wait(self._poll):
                break
            waited += self._poll
            if waited >= self._timeout and gesture.take():
                raise BurstTimeout("le thread principal est retenu")
        if gesture.error is not None:
            raise gesture.error
        return gesture.result

    def _start(self, gesture):
        """Poste le serveur ; si le thread principal le refuse, renonce au geste."""
        if self._post(self._serve):
            return
        with self._lock:
            self._serving = False
        if gesture.take():
            raise BurstClosed("le thread principal ne prend plus de geste")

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
                        self._before_yield()
                        return
                continue
            if gesture.take():
                try:
                    gesture.result = gesture.fn()
                except BaseException as error:  # rendu au worker, qui décide
                    gesture.error = error
                gesture.done.set()
            if self._clock() - started > self._turn:
                # Rendre la main à la boucle d'événements : elle repeint et écoute
                # les clics. Le worker repostera le serveur après un souffle.
                self._paused = True
                self._before_yield()
                return
