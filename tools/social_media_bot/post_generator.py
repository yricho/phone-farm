"""Offline generator for casual, everyday-life post texts (Indonesian).

The dashboard's **Generate** button fills the post text with a short status
like a real person would write about their day: what they are doing, how it
feels, sometimes a question to friends, an emoji or a hashtag. Everything is
assembled from local phrase banks - no network, no API key - and the phrases
follow the time of day and the day of the week, so a morning run does not post
about dinner.

Example::

    from post_generator import PostTextGenerator

    generator = PostTextGenerator()
    print(generator.generate())
    print(generator.generate_many(5))
"""

from __future__ import annotations

import random
import threading
from collections import deque
from datetime import datetime
from typing import Callable, Deque, Dict, List, Optional, Sequence

#: Upper bound for ``generate_many``.
MAX_BATCH = 50

#: Hour ranges (inclusive start, exclusive end) of each time-of-day bucket.
_TIME_BUCKETS = (
    ("pagi", 4, 10),
    ("siang", 10, 15),
    ("sore", 15, 18),
    ("malam", 18, 28),  # wraps past midnight (hour + 24 for 0-3)
)

_ACTIVITIES: Dict[str, Sequence[str]] = {
    "pagi": (
        "ngopi dulu sebelum mulai kerja",
        "bangun kepagian, akhirnya sempat jalan pagi keliling komplek",
        "sarapan nasi uduk di depan gang",
        "antar anak ke sekolah, jalanan lumayan lancar",
        "nyiram tanaman di teras sambil dengar burung",
        "olahraga ringan sepuluh menit, badan langsung enakan",
        "beli bubur ayam langganan, antreannya sudah panjang",
        "bikin teh hangat dan roti bakar seadanya",
        "~berangkat kerja lebih awal biar nggak kena macet",
        "jemur cucian mumpung matahari lagi bagus",
        "dengar podcast sambil siap-siap berangkat",
        "lihat langit pagi ini cerah banget",
    ),
    "siang": (
        "makan siang di warteg langganan",
        "~panas banget siang ini, es teh manis jadi penyelamat",
        "~istirahat sebentar habis meeting yang panjang",
        "pesan makanan online, nunggu abang ojolnya datang",
        "numpang ngadem di minimarket sebentar",
        "~kerjaan numpuk, tapi pelan-pelan beres juga",
        "nyobain warung bakso baru dekat kantor",
        "~ngantuk berat habis makan siang",
        "sempat tidur siang lima belas menit, lumayan seger",
        "beres-beres meja kerja yang sudah berantakan",
        "ngobrol santai sama teman kantor pas jam istirahat",
    ),
    "sore": (
        "sore-sore hujan, paling enak ditemani gorengan",
        "~pulang kerja kena macet seperti biasa",
        "jalan sore di taman dekat rumah",
        "nemenin anak main sepeda di depan rumah",
        "ngopi sore sambil lihat langit oranye",
        "mampir beli martabak buat orang rumah",
        "~akhirnya kerjaan hari ini selesai juga",
        "nyapu halaman sambil nunggu azan magrib",
        "main bola sama anak-anak komplek",
        "beli sayur di tukang sayur keliling",
        "duduk di teras, angin sorenya adem banget",
    ),
    "malam": (
        "masak mi instan pakai telur dan cabai rawit",
        "nonton film sambil rebahan",
        "~baru sampai rumah, langsung mandi air hangat",
        "~begadang beresin kerjaan yang belum selesai",
        "makan malam bareng keluarga",
        "lagi dengar lagu lama, jadi kangen masa sekolah",
        "~nyetrika baju buat besok",
        "ngobrol panjang sama teman lama lewat telepon",
        "cari angkringan buat nongkrong sebentar",
        "baca buku sebelum tidur",
        "~beres-beres dapur habis masak",
        "lihat bulan malam ini terang banget",
    ),
    "any": (
        "~bersih-bersih kamar yang sudah lama nggak dirapikan",
        "ketemu teman lama tanpa sengaja di jalan",
        "nyobain resep baru dari internet",
        "rapikan foto-foto lama di HP",
        "~servis motor yang sudah bunyi aneh dari kemarin",
        "belanja bulanan ke pasar",
        "ganti sprei dan buka jendela biar kamar segar",
        "~bantu tetangga angkat barang pindahan",
        "potong rambut, rasanya jadi lebih ringan",
        "telepon orang tua di kampung",
    ),
}

#: Activities starting with "~" are tiring; they get matching feelings/emojis.
_TIRED = "~"

_FEELINGS_COMMON = (
    "Bersyukur masih dikasih sehat.",
    "Nikmati saja prosesnya.",
    "Hidup memang begini, dijalani saja.",
)

_FEELINGS: Dict[str, Sequence[str]] = {
    "senang": _FEELINGS_COMMON
    + (
        "Alhamdulillah, hari ini terasa ringan.",
        "Hal kecil begini yang bikin bahagia.",
        "Sederhana, tapi cukup.",
        "Rasanya tenang.",
        "Nggak ada yang spesial, tapi hati senang.",
        "Lumayan buat naikin mood.",
    ),
    "lelah": _FEELINGS_COMMON
    + (
        "Capek, tapi tetap disyukuri.",
        "Pelan-pelan saja, yang penting jalan terus.",
        "Kadang memang butuh jeda sebentar.",
        "Semangat terus buat yang lagi berjuang.",
        "Sabar, sebentar lagi beres.",
        "Habis ini mau istirahat dulu.",
    ),
}

_QUESTIONS = (
    "Kalian lagi ngapain?",
    "Ada yang sama?",
    "Siapa yang juga begini?",
    "Gimana hari kalian?",
    "Kalian sendiri gimana?",
)

_REFLECTIONS = (
    "Nggak semua hari harus produktif. Istirahat juga bagian dari usaha.",
    "Bahagia itu sederhana: kopi hangat dan obrolan santai.",
    "Jangan lupa bersyukur untuk hal-hal kecil hari ini.",
    "Pelan bukan berarti berhenti.",
    "Hari yang biasa saja juga patut disyukuri.",
    "Kadang yang kita butuhkan cuma tidur cukup dan makan enak.",
    "Semua ada waktunya, nggak perlu buru-buru.",
    "Capek itu wajar, menyerah jangan.",
    "Rumah adalah tempat paling nyaman untuk pulang.",
    "Senyum dulu, urusan lain belakangan.",
)

_DAY_LINES: Dict[int, Sequence[str]] = {
    0: ("Senin lagi, semangat!", "Awal minggu, bismillah."),
    4: ("Jumat berkah.", "Akhirnya Jumat juga."),
    5: ("Akhir pekan, santai dulu.", "Sabtu yang tenang."),
    6: ("Minggu santai di rumah.", "Hari Minggu, waktunya istirahat."),
}

_EMOJIS: Dict[str, Sequence[str]] = {
    "senang": ("😊", "🙏", "✨", "😌", "☺️"),
    "lelah": ("😅", "🥱", "💪", "🙏"),
}

#: Extra emoji that only fit one time of day.
_TIME_EMOJIS: Dict[str, Sequence[str]] = {
    "pagi": ("☀️",),
    "malam": ("🌙",),
}

_HASHTAGS = (
    "#ceritahariini",
    "#dailylife",
    "#hariini",
    "#santai",
    "#bersyukur",
    "#keseharian",
)


# ----------------------------------------------------------------------
# Extra phrase banks: many more combinations, so a big rack rarely posts the
# same text twice (also the fallback when the AI cannot write texts).
# ----------------------------------------------------------------------
_MORE_ACTIVITIES: Dict[str, Sequence[str]] = {
    "pagi": (
        "masak nasi goreng sisa semalam buat sarapan",
        "jalan kaki ke pasar pagi beli sayur",
        "~kesiangan bangun, langsung buru-buru siap-siap",
        "sarapan lontong sayur dekat rumah",
        "minum air putih dulu sebelum ngopi",
        "senam pagi bareng ibu-ibu komplek",
        "~antre panjang di halte, busnya telat",
        "beli gorengan hangat buat teman ngopi",
        "baca berita sebentar sambil sarapan",
        "bersihin motor sebelum dipakai kerja",
        "nyapu teras sebelum berangkat",
        "dengar ayam berkokok, suasana kampung banget",
        "bikin bekal buat makan siang nanti",
        "lari pagi tiga kilo, lumayan keringetan",
        "~kejebak hujan pagi pas mau berangkat",
        "beli nasi kuning di ujung jalan",
        "nemenin orang tua jalan pagi",
        "rapikan tempat tidur dan buka gorden",
        "siram tanaman cabai di pot belakang",
        "~macet di perempatan, lampu merahnya lama banget",
    ),
    "siang": (
        "makan siang nasi padang, rendangnya juara",
        "~listrik sempat padam, kipas mati semua",
        "ngadem di masjid habis salat zuhur",
        "jajan es kelapa muda di pinggir jalan",
        "~ngantre di bank, nomor antreannya masih jauh",
        "nyobain mie ayam yang lagi rame dibicarakan",
        "pesan kopi susu gula aren buat penyemangat",
        "~panas terik, jalanan sampai bergelombang",
        "beli buah di pedagang keliling",
        "makan gado-gado bareng teman kerja",
        "~meeting molor, makan siangnya ikut molor",
        "mampir fotokopi dokumen sebentar",
        "ngecas HP sambil istirahat sebentar",
        "jemput adik pulang sekolah",
        "~antar paket ke rumah saudara di seberang kota",
        "masak sayur asem dan tempe goreng",
        "ngobrol sama tukang parkir yang ramah",
        "~bolak-balik ke ATM karena mesinnya error",
        "baca beberapa halaman buku di jam istirahat",
        "beli pulsa dan sekalian jajan cilok",
    ),
    "sore": (
        "main layangan sama anak tetangga",
        "~hujan deras, nunggu reda di teras warung",
        "beli es campur buat ngadem",
        "nonton anak-anak main bola di lapangan",
        "siram halaman biar nggak berdebu",
        "~pulang telat karena kerjaan mendadak",
        "jalan sore keliling kampung pakai sepeda",
        "beli cilok dan batagor di depan sekolah",
        "ngobrol sama tetangga di depan pagar",
        "foto senja dari atas jembatan",
        "~ban motor bocor di tengah jalan",
        "mampir ke rumah nenek sebentar",
        "bikin pisang goreng buat cemilan sore",
        "beres-beres gudang yang sudah penuh",
        "~antre bensin panjang banget sore ini",
        "lihat burung pulang ke sarang",
        "ngajak kucing main di halaman",
        "minum teh sambil dengar radio",
        "cuci motor sendiri biar hemat",
        "duduk di pinggir sawah, anginnya sejuk",
    ),
    "malam": (
        "makan sate ayam di pinggir jalan",
        "~lembur sampai larut, mata sudah berat",
        "nonton pertandingan bola bareng teman",
        "bikin mi rebus pas hujan malam",
        "main game sebentar buat hilangin penat",
        "~listrik padam, akhirnya ngobrol pakai lilin",
        "beli nasi goreng langganan, abangnya masih ingat pesananku",
        "rapikan jadwal buat besok",
        "nemenin anak belajar sebelum tidur",
        "dengar suara jangkrik, suasananya tenang",
        "~cucian numpuk, akhirnya dicicil malam ini",
        "video call sama keluarga di kampung",
        "baca komik lama yang ketemu di lemari",
        "makan martabak manis rame-rame",
        "~begadang nonton film sampai lupa waktu",
        "duduk di teras sambil ngopi malam",
        "jalan ke alun-alun lihat lampu kota",
        "tulis daftar belanja buat besok pagi",
        "~badan pegal, pijat sendiri pakai minyak angin",
        "dengar ceramah singkat sebelum tidur",
    ),
    "any": (
        "ganti oli motor di bengkel langganan",
        "~antre lama di puskesmas",
        "bayar listrik dan air bulan ini",
        "beli tanaman hias baru buat teras",
        "bantu ibu masak di dapur",
        "ketemu kucing lucu di depan rumah",
        "beli sepatu baru setelah yang lama jebol",
        "~lupa bawa dompet, untung ada teman",
        "dapat kiriman makanan dari tetangga",
        "nyobain kopi dari kedai kecil yang baru buka",
        "rapikan lemari pakaian, ternyata banyak yang kekecilan",
        "kirim paket buat saudara di luar kota",
        "nemu uang di saku celana lama",
        "~HP hampir habis baterai di jalan",
        "potong kuku dan rapikan jenggot",
        "pasang lampu baru di kamar mandi",
        "bantu teman pindahan kos",
        "jalan-jalan ke toko buku",
        "beli jajanan pasar buat orang rumah",
        "~seharian keliling cari spare part motor",
        "ikut kerja bakti bersihin selokan",
        "tanam bibit tomat di polybag",
        "ngajarin keponakan naik sepeda",
        "mampir ke warung kopi dekat terminal",
        "dengar lagu dangdut dari radio tetangga",
    ),
}

_MORE_FEELINGS: Dict[str, Sequence[str]] = {
    "senang": (
        "Hati jadi adem.",
        "Rezeki memang nggak ke mana.",
        "Senyum sendiri jadinya.",
        "Semoga besok juga begini.",
        "Nikmat yang sering terlupa.",
        "Sudah cukup bikin hari ini berarti.",
        "Nggak perlu mewah buat bahagia.",
        "Rasanya pengin diulang lagi.",
        "Pokoknya hari ini menyenangkan.",
        "Bersyukur banget.",
    ),
    "lelah": (
        "Besok pasti lebih baik.",
        "Tarik napas dulu, lanjut lagi.",
        "Yang penting sudah usaha.",
        "Tidur cepat malam ini kayaknya.",
        "Doakan kuat ya.",
        "Sedikit lagi, ayo.",
        "Nggak apa-apa, pelan-pelan.",
        "Badan capek, hati tetap senang.",
        "Ngopi dulu biar waras.",
        "Kuat-kuatin saja.",
    ),
}

_MORE_QUESTIONS = (
    "Ada rekomendasi tempat makan enak di sekitar sini?",
    "Kalian lebih suka pagi atau malam?",
    "Siapa yang hari ini juga sibuk?",
    "Ada yang punya cerita lucu hari ini?",
    "Kalian sudah makan belum?",
    "Lagi dengar lagu apa sekarang?",
    "Ada yang mau ikut?",
    "Biasanya kalian ngapain kalau lagi capek?",
    "Tim kopi atau tim teh?",
    "Akhir pekan nanti ada rencana?",
    "Siapa yang masih semangat?",
    "Ada yang kangen masa kecil juga?",
)

_MORE_REFLECTIONS = (
    "Rezeki sudah ada yang atur, tugas kita berusaha.",
    "Orang baik itu nyata, kadang datang dari arah yang nggak disangka.",
    "Jangan bandingkan prosesmu dengan orang lain.",
    "Sabar itu memang berat, tapi hasilnya manis.",
    "Berbuat baik nggak perlu menunggu kaya.",
    "Hari ini mungkin berat, tapi kamu sudah melewatinya.",
    "Yang dekat jangan sampai terlupa.",
    "Keluarga adalah alasan untuk terus semangat.",
    "Sedikit demi sedikit, lama-lama jadi bukit.",
    "Jaga kesehatan, karena itu harta paling mahal.",
    "Tersenyum itu gratis, tapi efeknya luar biasa.",
    "Teman yang baik itu yang tetap ada saat susah.",
    "Kerja keras tidak akan mengkhianati hasil.",
    "Hidup bukan perlombaan, jalani dengan tenang.",
    "Syukuri yang ada, perjuangkan yang belum.",
    "Kebahagiaan kecil kalau dikumpulkan jadi besar.",
    "Masalah datang untuk membuat kita lebih kuat.",
    "Belajar ikhlas itu proses seumur hidup.",
    "Waktu bersama orang tersayang nggak bisa dibeli.",
    "Mulai saja dulu, sempurnakan sambil jalan.",
    "Doa ibu adalah kekuatan terbesar.",
    "Tidak semua yang kita inginkan baik untuk kita.",
    "Istirahat sebentar bukan berarti kalah.",
    "Rumah bukan soal bangunan, tapi orang di dalamnya.",
    "Yang hari ini terasa berat, nanti jadi cerita.",
)

_GREETINGS: Dict[str, Sequence[str]] = {
    "pagi": ("Selamat pagi semuanya.", "Pagi, teman-teman.", "Assalamualaikum, selamat pagi.",
             "Pagi yang cerah.", "Semangat pagi!"),
    "siang": ("Selamat siang semuanya.", "Siang, teman-teman.", "Halo, selamat siang.",
              "Siang yang panas."),
    "sore": ("Selamat sore semuanya.", "Sore, teman-teman.", "Sore yang adem.",
             "Halo, selamat sore."),
    "malam": ("Selamat malam semuanya.", "Malam, teman-teman.", "Selamat beristirahat.",
              "Malam yang tenang."),
}

_WISHES = (
    "Semoga hari ini lancar untuk kita semua.",
    "Semoga rezeki kita dilancarkan.",
    "Semoga semua yang sakit segera sembuh.",
    "Semoga kita selalu diberi kesehatan.",
    "Semoga urusan kalian dimudahkan hari ini.",
    "Semoga capeknya jadi berkah.",
    "Semoga keluarga kita selalu dilindungi.",
    "Semoga besok lebih baik dari hari ini.",
    "Semoga semua impian pelan-pelan terwujud.",
    "Semoga hati kita selalu tenang.",
)

_OPENERS = ("Barusan", "Tadi", "Akhirnya", "Hari ini", "Habis", "Lagi", "Baru saja")

_MORE_DAY_LINES: Dict[int, Sequence[str]] = {
    0: ("Senin, mari mulai dengan semangat baru.", "Hari pertama minggu ini, bismillah."),
    1: ("Selasa, tetap semangat.", "Hari Selasa, kerjaan mulai jalan."),
    2: ("Rabu, sudah setengah minggu.", "Tengah minggu, tetap kuat."),
    3: ("Kamis, sebentar lagi akhir pekan.", "Malam Jumat, perbanyak doa."),
    4: ("Jumat, jangan lupa salat Jumat.", "Jumat yang penuh berkah."),
    5: ("Sabtu, saatnya istirahat.", "Weekend tiba!"),
    6: ("Minggu bersama keluarga.", "Minggu pagi, santai dulu."),
}

_MORE_EMOJIS: Dict[str, Sequence[str]] = {
    "senang": ("😄", "🥰", "🌸", "👍", "💚", "🤗", "😁", "🌻"),
    "lelah": ("😮‍💨", "😴", "☕", "🫠", "😓"),
}

_MORE_HASHTAGS = (
    "#ceritakita", "#hidupsederhana", "#syukur", "#harianku", "#momen",
    "#keluarga", "#semangat", "#santaidulu", "#kehidupan", "#ngopi",
)


def _merge() -> None:
    """Fold the extra banks into the base ones (kept separate for reading)."""
    global _QUESTIONS, _REFLECTIONS, _HASHTAGS
    for bucket, items in _MORE_ACTIVITIES.items():
        _ACTIVITIES[bucket] = tuple(_ACTIVITIES[bucket]) + tuple(items)
    for mood, items in _MORE_FEELINGS.items():
        _FEELINGS[mood] = tuple(_FEELINGS[mood]) + tuple(items)
    for mood, items in _MORE_EMOJIS.items():
        _EMOJIS[mood] = tuple(_EMOJIS[mood]) + tuple(items)
    for day, items in _MORE_DAY_LINES.items():
        _DAY_LINES[day] = tuple(_DAY_LINES.get(day, ())) + tuple(items)
    _QUESTIONS = tuple(_QUESTIONS) + _MORE_QUESTIONS
    _REFLECTIONS = tuple(_REFLECTIONS) + _MORE_REFLECTIONS
    _HASHTAGS = tuple(_HASHTAGS) + _MORE_HASHTAGS


_merge()


def time_bucket(moment: datetime) -> str:
    """Return ``pagi``, ``siang``, ``sore`` or ``malam`` for *moment*."""

    hour = moment.hour if moment.hour >= 4 else moment.hour + 24
    for name, start, end in _TIME_BUCKETS:
        if start <= hour < end:
            return name
    return "malam"


class PostTextGenerator:
    """Build random everyday-life status texts.

    Args:
        rng: Optional :class:`random.Random` (tests pass a seeded one).
        clock: Returns the current local time; drives the time-of-day phrases.
        recent: How many recent texts are remembered to avoid repeats.
    """

    def __init__(
        self,
        rng: Optional[random.Random] = None,
        clock: Callable[[], datetime] = datetime.now,
        recent: int = 100,
    ) -> None:
        self._rng = rng or random.Random()
        self._clock = clock
        self._recent: Deque[str] = deque(maxlen=max(1, int(recent)))
        self._lock = threading.Lock()

    def generate(self) -> str:
        """Return one post text, avoiding recently generated ones."""

        with self._lock:
            text = self._compose()
            for _ in range(20):
                if text not in self._recent:
                    break
                text = self._compose()
            self._recent.append(text)
            return text

    def generate_many(self, count: int) -> List[str]:
        """Return *count* distinct texts (``1..MAX_BATCH``)."""

        count = max(1, min(MAX_BATCH, int(count)))
        return [self.generate() for _ in range(count)]

    # ------------------------------------------------------------------
    def _compose(self) -> str:
        rng = self._rng
        now = self._clock()
        bucket = time_bucket(now)
        activity = rng.choice(
            list(_ACTIVITIES[bucket]) * 2 + list(_ACTIVITIES["any"])
        )
        mood = "lelah" if activity.startswith(_TIRED) else "senang"
        activity = activity.lstrip(_TIRED)
        style = rng.choices(
            ("feeling", "question", "day", "reflection", "plain", "greeting", "wish"),
            weights=(34, 15, 10, 13, 10, 10, 8),
        )[0]
        day_lines = _DAY_LINES.get(now.weekday())
        if style == "day" and not day_lines:
            style = "feeling"

        if style == "reflection":
            parts = [rng.choice(_REFLECTIONS)]
            mood = "senang"
        else:
            if style != "day" and rng.random() < 0.3:
                # "Barusan ngopi dulu..." reads more like a person typing
                activity = f"{rng.choice(_OPENERS).lower()} {activity}"
            sentence = _sentence(activity)
            if style == "feeling":
                parts = [sentence, rng.choice(_FEELINGS[mood])]
            elif style == "question":
                parts = [sentence, rng.choice(_QUESTIONS)]
            elif style == "day":
                parts = [rng.choice(day_lines), sentence]
            elif style == "greeting":
                parts = [rng.choice(_GREETINGS[bucket]), sentence]
                if rng.random() < 0.5:
                    parts.append(rng.choice(_WISHES))
            elif style == "wish":
                parts = [sentence, rng.choice(_WISHES)]
            else:
                parts = [sentence]

        text = " ".join(parts)
        if rng.random() < 0.6:
            emojis = list(_EMOJIS[mood]) + list(_TIME_EMOJIS.get(bucket, ()))
            text = f"{text} {rng.choice(emojis)}"
        if rng.random() < 0.2:
            tags = rng.sample(_HASHTAGS, k=rng.choice((1, 2)))
            text = f"{text}\n\n{' '.join(tags)}"
        return text


def _sentence(clause: str) -> str:
    """Capitalize the first letter and end *clause* with a full stop."""

    clause = " ".join(clause.split())
    if not clause:
        return clause
    clause = clause[0].upper() + clause[1:]
    if clause[-1] not in ".!?":
        clause += "."
    return clause


if __name__ == "__main__":  # pragma: no cover - manual preview
    generator = PostTextGenerator()
    for line in generator.generate_many(10):
        print(line)
        print("-" * 40)
