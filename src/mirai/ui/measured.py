"""Place les contrôles d'un parcours d'après la taille réelle de leurs textes.

Les boîtes sont dessinées en pixels, pour un texte de 18 pixels par ligne. La
même police en demande 23 sous macOS, et davantage selon la police du poste :
le texte est alors coupé. Ici, chaque contrôle est mesuré une fois à l'écran,
et ce qui le suit descend d'autant. Un texte qui tient déjà ne bouge rien.
"""

STACK_GAP = 4       # entre deux contrôles d'une même rangée, mis l'un sous l'autre


def _rows(boxes):
    """Les contrôles par rangée, de haut en bas : ceux qui se partagent une hauteur."""
    rows, bottom = [], None
    for name in sorted(boxes, key=lambda n: (boxes[n][1], boxes[n][0])):
        _x, y, _w, h = boxes[name]
        if bottom is None or y >= bottom:
            rows.append([])
            bottom = y + h
        rows[-1].append(name)
        bottom = max(bottom, y + h)
    return rows


def _columns(row, boxes):
    """Les contrôles d'une rangée par colonne. Ceux d'une même place se
    remplacent à l'écran (« Vérifier », « Me connecter ») : une seule colonne."""
    columns = {}
    for name in row:
        columns.setdefault(boxes[name][0], []).append(name)
    return [columns[x] for x in sorted(columns)]


def _widths(columns, boxes, width_of):
    """La place de chaque colonne, [(x, largeur)] ; None si la rangée est trop étroite."""
    places = [(boxes[c[0]][0], max(boxes[n][2] for n in c)) for c in columns]
    needs = [max(width_of(n) for n in c) for c in columns]
    if all(need <= w for need, (_x, w) in zip(needs, places, strict=True)):
        return places
    gaps = [places[i + 1][0] - places[i][0] - places[i][1] for i in range(len(places) - 1)]
    left, right = places[0][0], places[-1][0] + places[-1][1]
    spare = right - left - sum(gaps) - sum(needs)
    if spare < 0:
        return None
    share, out, x = spare // len(columns), [], left
    for index, need in enumerate(needs):
        w = right - x if index == len(needs) - 1 else need + share
        out.append((x, w))
        x += w + (gaps[index] if index < len(gaps) else 0)
    return out


def arrange(boxes, width_of, height_of, elastic=()):
    """La place de chaque contrôle : {nom: (x, y, largeur, hauteur)}.

    `width_of(nom)` : la largeur que demande un bouton, 0 pour un texte qui
    passe à la ligne. `height_of(nom, largeur)` : la hauteur que demande le
    texte, None s'il ne se mesure pas. `elastic` : les zones de texte variable,
    qui prennent la hauteur de ce qu'elles disent, et rien quand elles sont vides."""
    placed, shift = {}, 0

    def height(name, width):
        drawn, needed = boxes[name][3], height_of(name, width)
        if needed is None:
            return drawn
        return needed if name in elastic else max(drawn, needed)

    for row in _rows(boxes):
        top = min(boxes[n][1] for n in row)
        bottom = max(boxes[n][1] + boxes[n][3] for n in row)
        columns = _columns(row, boxes)
        places = _widths(columns, boxes, width_of) if len(columns) > 1 else None
        end = top
        if places is None and len(columns) > 1:
            left = min(boxes[n][0] for n in row)
            full = max(boxes[n][0] + boxes[n][2] for n in row) - left
            y = top
            for column in columns:
                tallest = max(height(n, full) for n in column)
                for name in column:
                    placed[name] = (left, y + shift, full, height(name, full))
                end = y + tallest
                y = end + STACK_GAP
        else:
            for index, column in enumerate(columns):
                for name in column:
                    x, y, w, _h = boxes[name]
                    if places is not None:
                        x, w = places[index]
                    h = height(name, w)
                    placed[name] = (x, y + shift, w, h)
                    end = max(end, y + h)
        shift += end - bottom
    return placed
