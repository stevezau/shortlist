"""What the ready-made rows are called in each language a row can be named in (#335).

Keyed by template id, plus the two names that are no template's: a movie night's, and the one "Choose your rows"
gives a household's popular row. A template that is missing here is named by its AI list or season, not by words.

A library can be called anything ("Film", "Serier"), so a name never inflects a word to agree with it: it says
"{library_name}: …" or "…: {library_name}" instead. The Watchlist is called what Plex calls it in that language.
"""

from __future__ import annotations

from shortlist.engine.themes.season_names import DEFAULT_ROW_LANGUAGE

MOVIE_NIGHT = "movie-night-together"
WATCHED_AT_HOME = "watched-at-home"

ROW_NAMES: dict[str, dict[str, str]] = {
    "da": {
        "picked-for-you": "✨ {library_name}: et udvalg til dig",
        "because-you-just-finished": "🏁 Fordi du lige har set {top_seed}",
        "because-you-watched": "🎯 Fordi du så {top_seed}",
        "seen-it-already": "☕ {library_name} du allerede har set",
        "your-requests": "📬 {library_name} du har bedt om",
        "from-your-watchlist": "🔖 {library_name} fra din Se senere-liste",
        "trailers": "{library_name}: tilføj til Se senere for at få titlen",
        "fresh-finds": "🌱 Nyt at prøve: {library_name}",
        "seasonal": "{season_emoji} {season}: vores udvalg",
        "from-the-vault": "🕰️ {library_name} fra gemmerne",
        "popular-here": "👥 Populært på denne server: {library_name}",
        "movie-night": "🍿 Aftenens {library_name}",
        "more-tv": "📺 Mere at se: {library_name}",
        WATCHED_AT_HOME: "👥 {library_name} vi har set på det seneste",
        MOVIE_NIGHT: "Filmaften",
    },
    "nl": {
        "picked-for-you": "✨ {library_name}: een selectie voor jou",
        "because-you-just-finished": "🏁 Omdat je net {top_seed} hebt gezien",
        "because-you-watched": "🎯 Omdat je {top_seed} hebt gekeken",
        "seen-it-already": "☕ Al gezien: {library_name}",
        "your-requests": "📬 Door jou aangevraagd: {library_name}",
        "from-your-watchlist": "🔖 {library_name} van je kijklijst",
        "trailers": "{library_name}: zet op je kijklijst om de titel te krijgen",
        "fresh-finds": "🌱 Nieuw om te proberen: {library_name}",
        "seasonal": "{season_emoji} {season}: onze selectie",
        "from-the-vault": "🕰️ {library_name} uit de oude doos",
        "popular-here": "👥 Populair op deze server: {library_name}",
        "movie-night": "🍿 Voor vanavond: {library_name}",
        "more-tv": "📺 Meer om te kijken: {library_name}",
        WATCHED_AT_HOME: "👥 Wat we de laatste tijd keken: {library_name}",
        MOVIE_NIGHT: "Filmavond",
    },
    "fr": {
        "picked-for-you": "✨ {library_name} : une sélection pour vous",
        "because-you-just-finished": "🏁 Parce que vous venez de terminer {top_seed}",
        "because-you-watched": "🎯 Parce que vous avez regardé {top_seed}",
        "seen-it-already": "☕ À revoir : {library_name}",
        "your-requests": "📬 À votre demande : {library_name}",
        "from-your-watchlist": "🔖 {library_name} de votre Watchlist",
        "trailers": "{library_name} : ajoutez à la Watchlist pour obtenir le titre",
        "fresh-finds": "🌱 À découvrir : {library_name}",
        "seasonal": "{season_emoji} {season} : notre sélection",
        "from-the-vault": "🕰️ Dans les archives : {library_name}",
        "popular-here": "👥 Populaire sur ce serveur : {library_name}",
        "movie-night": "🍿 Pour ce soir : {library_name}",
        "more-tv": "📺 Encore à voir : {library_name}",
        WATCHED_AT_HOME: "👥 Ce que nous regardons : {library_name}",
        MOVIE_NIGHT: "Soirée film",
    },
    "de": {
        "picked-for-you": "✨ {library_name}: eine Auswahl für dich",
        "because-you-just-finished": "🏁 Weil du gerade {top_seed} zu Ende gesehen hast",
        "because-you-watched": "🎯 Weil du {top_seed} gesehen hast",
        "seen-it-already": "☕ Schon gesehen: {library_name}",
        "your-requests": "📬 Von dir gewünscht: {library_name}",
        "from-your-watchlist": "🔖 {library_name} von deiner Merkliste",
        "trailers": "{library_name}: zur Merkliste hinzufügen, um den Titel zu bekommen",
        "fresh-finds": "🌱 Neu zum Ausprobieren: {library_name}",
        "seasonal": "{season_emoji} {season}: unsere Auswahl",
        "from-the-vault": "🕰️ {library_name} aus dem Archiv",
        "popular-here": "👥 Beliebt auf diesem Server: {library_name}",
        "movie-night": "🍿 Für heute Abend: {library_name}",
        "more-tv": "📺 Mehr zum Schauen: {library_name}",
        WATCHED_AT_HOME: "👥 Zuletzt bei uns gesehen: {library_name}",
        MOVIE_NIGHT: "Filmabend",
    },
    "it": {
        "picked-for-you": "✨ {library_name}: una selezione per te",
        "because-you-just-finished": "🏁 Perché hai appena finito {top_seed}",
        "because-you-watched": "🎯 Perché hai guardato {top_seed}",
        "seen-it-already": "☕ Da rivedere: {library_name}",
        "your-requests": "📬 Su tua richiesta: {library_name}",
        "from-your-watchlist": "🔖 {library_name} dalla tua Watchlist",
        "trailers": "{library_name}: aggiungi alla Watchlist per avere il titolo",
        "fresh-finds": "🌱 Novità da provare: {library_name}",
        "seasonal": "{season_emoji} {season}: la nostra selezione",
        "from-the-vault": "🕰️ {library_name} dall'archivio",
        "popular-here": "👥 Di tendenza su questo server: {library_name}",
        "movie-night": "🍿 Per stasera: {library_name}",
        "more-tv": "📺 Altro da guardare: {library_name}",
        WATCHED_AT_HOME: "👥 Quello che stiamo guardando: {library_name}",
        MOVIE_NIGHT: "Serata film",
    },
    "no": {
        "picked-for-you": "✨ {library_name}: et utvalg til deg",
        "because-you-just-finished": "🏁 Fordi du nettopp så ferdig {top_seed}",
        "because-you-watched": "🎯 Fordi du så {top_seed}",
        "seen-it-already": "☕ {library_name} du allerede har sett",
        "your-requests": "📬 {library_name} du har bedt om",
        "from-your-watchlist": "🔖 {library_name} fra huskelisten din",
        "trailers": "{library_name}: legg til i huskelisten for å få tittelen",
        "fresh-finds": "🌱 Nytt å prøve: {library_name}",
        "seasonal": "{season_emoji} {season}: vårt utvalg",
        "from-the-vault": "🕰️ {library_name} fra arkivet",
        "popular-here": "👥 Populært på denne serveren: {library_name}",
        "movie-night": "🍿 Kveldens {library_name}",
        "more-tv": "📺 Mer å se: {library_name}",
        WATCHED_AT_HOME: "👥 {library_name} vi har sett i det siste",
        MOVIE_NIGHT: "Filmkveld",
    },
    "pl": {
        # Polish past tense takes the viewer's gender ("obejrzałeś", "obejrzałaś"), so these name the watch instead.
        "picked-for-you": "✨ {library_name}: wybór dla Ciebie",
        "because-you-just-finished": "🏁 Zaraz po obejrzeniu: {top_seed}",
        "because-you-watched": "🎯 Po obejrzeniu: {top_seed}",
        "seen-it-already": "☕ Obejrzyj ponownie: {library_name}",
        "your-requests": "📬 Na Twoje życzenie: {library_name}",
        "from-your-watchlist": "🔖 {library_name} z listy obserwowanych",
        "trailers": "{library_name}: dodaj do obserwowanych, aby otrzymać tytuł",
        "fresh-finds": "🌱 Coś nowego: {library_name}",
        "seasonal": "{season_emoji} {season}: nasz wybór",
        "from-the-vault": "🕰️ {library_name} z archiwum",
        "popular-here": "👥 Popularne na tym serwerze: {library_name}",
        "movie-night": "🍿 Na dzisiejszy wieczór: {library_name}",
        "more-tv": "📺 Więcej do obejrzenia: {library_name}",
        WATCHED_AT_HOME: "👥 Co ostatnio oglądamy: {library_name}",
        MOVIE_NIGHT: "Wieczór filmowy",
    },
    "pt-BR": {
        "picked-for-you": "✨ {library_name}: uma seleção para você",
        "because-you-just-finished": "🏁 Porque você acabou de assistir a {top_seed}",
        "because-you-watched": "🎯 Porque você assistiu a {top_seed}",
        "seen-it-already": "☕ Para ver de novo: {library_name}",
        "your-requests": "📬 A seu pedido: {library_name}",
        "from-your-watchlist": "🔖 {library_name} da sua lista",
        "trailers": "{library_name}: adicione à Minha Lista para receber o título",
        "fresh-finds": "🌱 Novidades para experimentar: {library_name}",
        "seasonal": "{season_emoji} {season}: nossa seleção",
        "from-the-vault": "🕰️ {library_name} do fundo do baú",
        "popular-here": "👥 Popular neste servidor: {library_name}",
        "movie-night": "🍿 Para hoje à noite: {library_name}",
        "more-tv": "📺 Mais para assistir: {library_name}",
        WATCHED_AT_HOME: "👥 O que estamos assistindo: {library_name}",
        MOVIE_NIGHT: "Noite de cinema",
    },
    "es": {
        "picked-for-you": "✨ {library_name}: una selección para ti",
        "because-you-just-finished": "🏁 Porque acabas de terminar {top_seed}",
        "because-you-watched": "🎯 Porque viste {top_seed}",
        "seen-it-already": "☕ Para volver a ver: {library_name}",
        "your-requests": "📬 A petición tuya: {library_name}",
        "from-your-watchlist": "🔖 {library_name} de tu lista de seguimiento",
        "trailers": "{library_name}: añade a tu lista de seguimiento para tener el título",
        "fresh-finds": "🌱 Algo nuevo que probar: {library_name}",
        "seasonal": "{season_emoji} {season}: nuestra selección",
        "from-the-vault": "🕰️ {library_name} del archivo",
        "popular-here": "👥 Popular en este servidor: {library_name}",
        "movie-night": "🍿 Para esta noche: {library_name}",
        "more-tv": "📺 Más para ver: {library_name}",
        WATCHED_AT_HOME: "👥 Lo que estamos viendo: {library_name}",
        MOVIE_NIGHT: "Noche de cine",
    },
    "sv": {
        "picked-for-you": "✨ {library_name}: ett urval för dig",
        "because-you-just-finished": "🏁 Eftersom du nyss såg klart {top_seed}",
        "because-you-watched": "🎯 Eftersom du såg {top_seed}",
        "seen-it-already": "☕ {library_name} du redan har sett",
        "your-requests": "📬 {library_name} du har bett om",
        "from-your-watchlist": "🔖 {library_name} från din bevakningslista",
        "trailers": "{library_name}: lägg till i bevakningslistan för att få titeln",
        "fresh-finds": "🌱 Nytt att prova: {library_name}",
        "seasonal": "{season_emoji} {season}: vårt urval",
        "from-the-vault": "🕰️ {library_name} från arkivet",
        "popular-here": "👥 Populärt på den här servern: {library_name}",
        "movie-night": "🍿 Kvällens {library_name}",
        "more-tv": "📺 Mer att se: {library_name}",
        WATCHED_AT_HOME: "👥 {library_name} vi har sett på sistone",
        MOVIE_NIGHT: "Filmkväll",
    },
}


def row_name(key: str, english: str, language: str = DEFAULT_ROW_LANGUAGE) -> str:
    """A ready-made row's name in ``language``, or its English one where there is no other.

    Args:
        key: A template id, `MOVIE_NIGHT` or `WATCHED_AT_HOME`.
        english: The name in English.
        language: A code from `season_names.ROW_LANGUAGES`.
    """
    return ROW_NAMES.get(language, {}).get(key, english)
