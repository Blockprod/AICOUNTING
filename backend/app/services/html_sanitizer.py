"""
AICOUNTING - Assainissement du HTML produit par le LLM (étape S3.2)
===================================================================
Les textes rédigés par le LLM (résolutions du PV d'AG, confidentialité) sont
injectés dans les documents avec ``|safe`` / ``Markup``. Sans filtrage, une
sortie du modèle (ou un nom de société saisi par l'utilisateur et repris dans
les textes de repli) contenant ``<script>``, ``onerror=`` ou ``javascript:``
serait exécutée dans l'aperçu du navigateur et lors du rendu PDF Chromium.

Filtrage par LISTE BLANCHE, sans dépendance externe (html.parser) :
    - balises conservées : p, strong, em, b, i, u, ul, ol, li, br — SANS aucun
      attribut ;
    - contenu de script, style, iframe, object, embed, template, noscript,
      svg, math supprimé entièrement ;
    - toute autre balise est retirée mais son texte est conservé ;
    - tout texte est ré-échappé.
"""

from __future__ import annotations

from html import escape
from html.parser import HTMLParser

ALLOWED_TAGS = frozenset({"p", "strong", "em", "b", "i", "u", "ul", "ol", "li", "br"})
VOID_TAGS = frozenset({"br"})
DROP_CONTENT_TAGS = frozenset({
    "script", "style", "iframe", "object", "embed", "template",
    "noscript", "svg", "math", "head", "title",
})


class _Sanitizer(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self._drop_depth = 0
        self._open: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ANN001
        tag = tag.lower()
        if tag in DROP_CONTENT_TAGS:
            self._drop_depth += 1
            return
        if self._drop_depth or tag not in ALLOWED_TAGS:
            return
        self.out.append(f"<{tag}>")          # attributs volontairement ignorés
        if tag not in VOID_TAGS:
            self._open.append(tag)

    def handle_startendtag(self, tag: str, attrs) -> None:  # noqa: ANN001
        tag = tag.lower()
        if not self._drop_depth and tag in VOID_TAGS:
            self.out.append(f"<{tag}>")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in DROP_CONTENT_TAGS:
            self._drop_depth = max(0, self._drop_depth - 1)
            return
        if self._drop_depth or tag not in ALLOWED_TAGS or tag in VOID_TAGS:
            return
        if tag in self._open:
            # Ferme proprement les balises restées ouvertes entre-temps.
            while self._open:
                t = self._open.pop()
                self.out.append(f"</{t}>")
                if t == tag:
                    break

    def handle_data(self, data: str) -> None:
        if not self._drop_depth:
            self.out.append(escape(data, quote=False))

    def result(self) -> str:
        self.close()
        while self._open:
            self.out.append(f"</{self._open.pop()}>")
        return "".join(self.out)


def sanitize_llm_html(text: str | None) -> str:
    """Retourne un fragment HTML sûr (liste blanche, sans attributs)."""
    if not text:
        return ""
    parser = _Sanitizer()
    parser.feed(str(text))
    return parser.result()
