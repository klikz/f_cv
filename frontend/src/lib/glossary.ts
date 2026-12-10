/**
 * Atamalar lug'ati — butun tizimda bir xil ishlatiladigan o'zbekcha UI atamalari (PLAN.md 4.1.1).
 * Texnik atama ishlatilganda yonida (?) belgisi shu izohni ko'rsatadi: <Term id="roi" />.
 */
export const glossary = {
  analysisStream: {
    term: 'Tahlil oqimi',
    hint: "Kameraning qaysi oqimi (asosiy yoki sub) sanash va uskuna tahlili uchun ishlatiladi. Shakllar shu oqim kadri ustiga chiziladi.",
  },
  mainStream: {
    term: 'Asosiy oqim',
    hint: "Kameraning yuqori sifatli oqimi (main, 1080p/4MP). Aniqlik yuqori, lekin dekod qimmatroq.",
  },
  subStream: {
    term: 'Sub oqim',
    hint: "Kameraning past sifatli qo'shimcha oqimi. Kameralar panelida ko'rsatish uchun ishlatiladi.",
  },
  roi: {
    term: 'ROI hududi',
    hint: "Kadrdagi tahlil qilinadigan soha (poligon). Undan tashqaridagi narsalar hisobga olinmaydi.",
  },
  countLine: {
    term: "Kesib o'tish chizig'i",
    hint: "Mahsulot shu chiziqni kesib o'tganda sanaladi. Strelka sanash yo'nalishini ko'rsatadi.",
  },
  direction: {
    term: "Yo'nalish",
    hint: "Qaysi tomonga kesib o'tish sanaladi: A→B, B→A yoki ikkalasi (alohida hisob).",
  },
  uncertainCount: {
    term: 'Noaniq sanoq',
    hint: "Tizim mahsulot turini ishonchli aniqlay olmagan sanoq. Sanoqlar jurnalida to'g'rilanadi.",
  },
  controlZone: {
    term: 'Nazorat zonasi',
    hint: "Uskunadan tashqaridagi qo'zg'almas joy. Kamera titrasa, shu zona bo'yicha kadr tekislanadi va qolgan titrash umumiy harakatdan ayiriladi.",
  },
  maxPause: {
    term: 'Maks. pauza',
    hint: "Ish davomida uskuna tinch turishi mumkin bo'lgan eng uzun vaqt (masalan, press har siklda tayanchda turadi). Bo'sh qoldirilsa — etalon sikldan avtomatik.",
  },
  excludeZone: {
    term: 'Istisno zonasi',
    hint: "Harakati hisobga olinmaydigan joy (masalan, miltillovchi lampa).",
  },
  cycle: {
    term: 'Sikl',
    hint: "Uskunaning bitta to'liq ish harakati (masalan, press bir marta tushib-ko'tarilishi).",
  },
  referenceCycle: {
    term: 'Etalon sikl vaqti',
    hint: "Normal sikl davomiyligi. Undan sezilarli uzoq sikllar mikro-to'xtash hisoblanadi.",
  },
  methodZone: {
    term: 'Zona harakati',
    hint: "Ish vaqtini aniqlash usuli: ROI ichida harakatlanayotgan piksellar foizi bo'yicha holat, tayanch kadr yoki harakat cho'qqilari bo'yicha sikl. Katta harakatlanuvchi zona (konveyer, stanok) uchun.",
  },
  methodKeypoint: {
    term: 'Nuqta kuzatuvi',
    hint: "Ish vaqtini aniqlash usuli: uskunaning bitta nuqtasi (porshen, richag, robot qo'li) kuzatiladi. Nuqta etalon harakat pozitsiyalaridan (A → B → … → A) ketma-ket o'tsa — 1 sikl. Holat faqat sikllardan aniqlanadi.",
  },
  methodV2: {
    term: 'V2',
    hint: "Ish vaqtini aniqlash usuli (cv_grok mantig'i): harakat zonasidagi impulslar yoki o'rgatilgan sikl shakli, ixtiyoriy lampa va nazorat zonasi, zonada odam bo'lsa harakat hisobga olinmaydi. Sikl to'xtasa — kutish taymeri (idle) o'tgach butun pauza orqaga sanab to'xtash hisoblanadi; qisqa pauza ish vaqtiga kiradi.",
  },
  v2Idle: {
    term: "To'xtash taymeri",
    hint: "Oxirgi sikl dalilidan keyin shuncha vaqt yangi sikl bo'lmasa — uskuna to'xtagan deb tasdiqlanadi va to'xtash pauza boshidan hisoblanadi. Undan qisqa pauza ish vaqtiga kiradi. Sikl vaqtining kamida 2 baravari.",
  },
  v2Resume: {
    term: 'Qayta ishga tushish sikllari',
    hint: "To'xtagan uskuna \"ishlayapti\" deb hisoblanishi uchun ketma-ket kerakli sikllar soni (tasodifiy bitta harakat — ish emas).",
  },
  v2Reference: {
    term: 'Nazorat (reference) zonasi',
    hint: "Uskuna yonidagi qimirlamaydigan joy. U yerda keskin o'zgarish — yorug'lik almashgan (uskuna emas): shu payt \"noma'lum\" hisoblanadi.",
  },
  v2Lamp: {
    term: 'Lampa zonasi',
    hint: "Uskunaning ish lampasi atrofidagi kichik hudud. Lampa (blinking ham) yonib tursa — ishlayapti.",
  },
  v2Veto: {
    term: 'Odam vetosi',
    hint: "Harakat zonasining ≥10% ini odam to'sib tursa, harakat hisobga olinmaydi; 10 s dan oshsa — \"noma'lum\". COCO odam modeli inference-server orqali.",
  },
  v2Template: {
    term: "O'rgatilgan sikl shakli",
    hint: "Operator 10–20 siklni belgilaydi; harakat shakli shablon bo'ladi va faqat shunga o'xshash harakat sikl sanaladi (qo'l yoki titrash emas). 3 tagacha variant.",
  },
  kpPoint: {
    term: 'Kuzatiladigan nuqta',
    hint: "Uskunaning harakatlanuvchi, teksturali (chegarasi, belgisi aniq) qismi. Tayanch kadrda tanlanadi va har kadrda shu ko'rinish qidiriladi.",
  },
  kpReference: {
    term: 'Harakat etaloni',
    hint: "Bitta to'liq siklning trayektoriyasidan olingan pozitsiyalar: A — boshlang'ich joy, B, C… — burilish nuqtalari. Grafikda bitta siklni belgilab olinadi, kadrda surib tuzatish mumkin.",
  },
  kpTolerance: {
    term: 'Bardosh',
    hint: "Nuqta pozitsiyaga qanchalik yaqin kelsa \"yetdi\" hisoblanadi — yo'l uzunligining foizi (kadrda doira bilan ko'rsatiladi). Kichik — aniqroq, lekin tebranishda sikl o'tkazib yuborilishi mumkin.",
  },
  kpWait: {
    term: 'Kutish vaqti',
    hint: "Oxirgi sikldan (yoki nuqta A dan chiqqanidan) keyin shuncha vaqt yangi sikl bo'lmasa — to'xtagan. Bo'sh qoldirilsa: min. to'xtash va 2 × etalon sikldan kattasi.",
  },
  homePosition: {
    term: 'Tayanch holat',
    hint: "Uskunaning boshlang'ich (\"uy\") ko'rinishi. Sikl — shu holatdan chiqib, unga qaytish.",
  },
  fovMatch: {
    term: "Ko'rish maydoni bir xil",
    hint: "Asosiy va sub oqim kadri bir xil sohani ko'rsatadi. Belgilansa, AI qatlami sub oqim ustida to'g'ri chiziladi.",
  },
  aiVision: {
    term: 'AI Vision',
    hint: "Video ustida ROI, chiziq, aniqlangan mahsulotlar va harakat sohalarini ko'rsatish.",
  },
  coverageGap: {
    term: 'Sanalmagan oraliq',
    hint: "Kamera uzilgan, train ketgan yoki servis o'chgan vaqt. Bu oraliqda ma'lumot to'liq emas.",
  },
  modelVersion: {
    term: 'Model versiyasi',
    hint: "Mahsulot modelining train qilingan nusxasi. Faqat bitta versiya faol bo'ladi.",
  },
  engine: {
    term: 'Engine',
    hint: "GPU da tez ishlashi uchun TensorRT formatiga o'girilgan model.",
  },
  packaging: {
    term: 'Qadoq holati',
    hint: 'Mahsulot qutida yoki qutisiz ekanligi.',
  },
  readiness: {
    term: 'Tayyorlik',
    hint: "Mahsulotni train qilish uchun yetarli belgilangan rasm bor-yo'qligi (tavsiya ≥100–150 ta ramka).",
  },
  shiftDate: {
    term: 'Smena sanasi',
    hint: "Yarim tundan o'tuvchi smena boshlangan sana. Masalan 19:00–08:00 smenasidagi 00:30 dagi sanoq kechagi sanaga tegishli.",
  },
  heartbeat: {
    term: 'Servis holati',
    hint: "Har servis har 2 soniyada \"tirikman\" signali yuboradi. Signal kelmay qolsa, servis javob bermayapti deb ko'rsatiladi.",
  },
} as const satisfies Record<string, { term: string; hint: string }>

export type GlossaryId = keyof typeof glossary
