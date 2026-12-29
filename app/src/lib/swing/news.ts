import { SWING_RULE, type SwingNews } from "./types";

/**
 * Headlines for one company from Google News' RSS search: free, no key, Indian edition.
 *
 * Only the company's public name is sent. Headlines, source, time and link are all that is kept;
 * the story stays on the publisher's page.
 */

const TIMEOUT_MS = 10_000;

/**
 * What the papers call a company, where that is not its registered name. All-capital names are
 * matched as written, so "SAIL" is not every ship that sails.
 */
const PRESS_NAMES: Record<string, string[]> = {
  ADANIENSOL: ["Adani Energy"],
  ADANIGREEN: ["Adani Green"],
  ADANIPORTS: ["Adani Ports"],
  ALKEM: ["Alkem"],
  APOLLOHOSP: ["Apollo Hospitals"],
  ATGL: ["Adani Total Gas"],
  AUBANK: ["AU Small Finance Bank", "AU SFB"],
  BDL: ["Bharat Dynamics", "BDL"],
  BEL: ["Bharat Electronics", "BEL"],
  BHEL: ["BHEL", "Bharat Heavy Electricals"],
  BOSCHLTD: ["Bosch Ltd", "Bosch India", "Bosch share", "Bosch shares"],
  BPCL: ["BPCL", "Bharat Petroleum"],
  BRITANNIA: ["Britannia"],
  BSE: ["BSE Ltd", "BSE share", "BSE shares", "BSE stock"],
  CGPOWER: ["CG Power"],
  CHOLAFIN: ["Cholamandalam", "Chola Finance"],
  COLPAL: ["Colgate"],
  CONCOR: ["Container Corporation", "CONCOR"],
  DABUR: ["Dabur"],
  DIVISLAB: ["Divi's", "Divis Lab"],
  DIXON: ["Dixon Technologies", "Dixon Tech"],
  DMART: ["DMart", "Avenue Supermarts"],
  DRREDDY: ["Dr Reddy", "Dr. Reddy"],
  ENRIN: ["Siemens Energy India", "Siemens Energy share", "Siemens Energy shares"],
  ETERNAL: ["Eternal", "Zomato"],
  GAIL: ["GAIL"],
  GLENMARK: ["Glenmark"],
  GMRAIRPORT: ["GMR Airports", "GMR Infra"],
  GODREJCP: ["Godrej Consumer", "GCPL"],
  GRASIM: ["Grasim"],
  GROWW: ["Groww"],
  "GVT&D": ["GE Vernova T&D", "GE Vernova TD"],
  HAL: ["HAL", "Hindustan Aeronautics"],
  HAVELLS: ["Havells"],
  HCLTECH: ["HCLTech", "HCL Tech", "HCL Technologies"],
  HDFCAMC: ["HDFC AMC"],
  HDFCLIFE: ["HDFC Life"],
  HINDALCO: ["Hindalco"],
  HINDPETRO: ["HPCL", "Hindustan Petroleum"],
  HINDUNILVR: ["HUL", "Hindustan Unilever"],
  HUDCO: ["HUDCO"],
  HYUNDAI: ["Hyundai Motor India", "Hyundai India"],
  ICICIAMC: ["ICICI Prudential AMC", "ICICI Pru AMC"],
  ICICIGI: ["ICICI Lombard"],
  IDEA: ["Vodafone Idea", "Voda Idea"],
  INDHOTEL: ["Indian Hotels", "IHCL"],
  INDIGO: ["IndiGo", "InterGlobe Aviation"],
  IOC: ["Indian Oil", "IOC", "IOCL"],
  IRCTC: ["IRCTC"],
  IREDA: ["IREDA"],
  IRFC: ["IRFC"],
  JIOFIN: ["Jio Financial"],
  KOTAKBANK: ["Kotak Mahindra Bank", "Kotak Bank"],
  LENSKART: ["Lenskart"],
  LGEINDIA: ["LG Electronics India"],
  LICHSGFIN: ["LIC Housing"],
  LODHA: ["Lodha", "Macrotech"],
  LT: ["Larsen & Toubro", "L&T"],
  LTF: ["L&T Finance"],
  LTM: ["LTIMindtree", "LTM"],
  "M&M": ["M&M", "Mahindra & Mahindra"],
  "M&MFIN": ["M&M Financial", "Mahindra Finance"],
  MAXHEALTH: ["Max Healthcare"],
  MAZDOCK: ["Mazagon Dock"],
  MCX: ["MCX share", "MCX shares", "MCX stock", "Multi Commodity Exchange"],
  MFSL: ["Max Financial"],
  MOTHERSON: ["Motherson"],
  MOTILALOFS: ["Motilal Oswal Financial"],
  NATIONALUM: ["NALCO", "Nalco", "National Aluminium"],
  NAUKRI: ["Info Edge", "Naukri"],
  NESTLEIND: ["Nestle India", "Nestlé India"],
  NYKAA: ["Nykaa"],
  OFSS: ["Oracle Financial"],
  ONGC: ["ONGC"],
  PAYTM: ["Paytm", "One 97"],
  PFC: ["PFC", "Power Finance Corp"],
  PIDILITIND: ["Pidilite"],
  PNB: ["PNB", "Punjab National Bank"],
  POLICYBZR: ["PB Fintech", "Policybazaar"],
  POLYCAB: ["Polycab"],
  POWERGRID: ["Power Grid", "PowerGrid"],
  POWERINDIA: ["Hitachi Energy India", "Hitachi Energy share", "Hitachi Energy shares"],
  PRESTIGE: ["Prestige Estates"],
  RECLTD: ["REC Ltd", "REC share", "REC shares", "REC stock"],
  RELIANCE: ["Reliance Industries", "RIL"],
  RVNL: ["RVNL", "Rail Vikas"],
  SAIL: ["SAIL", "Steel Authority"],
  SBICARD: ["SBI Card", "SBI Cards"],
  SBILIFE: ["SBI Life"],
  SBIN: ["SBI", "State Bank of India"],
  SIEMENS: ["Siemens Ltd", "Siemens India", "Siemens share", "Siemens shares"],
  SUNPHARMA: ["Sun Pharma"],
  SUZLON: ["Suzlon"],
  TATACONSUM: ["Tata Consumer"],
  TCS: ["TCS", "Tata Consultancy"],
  TIINDIA: ["Tube Investments"],
  TITAN: ["Titan Company", "Titan share", "Titan shares", "Titan stock"],
  TMCV: ["Tata Motors"],
  TMPV: ["Tata Motors PV", "Tata Motors Passenger", "TMPV"],
  TORNTPHARM: ["Torrent Pharma"],
  TVSMOTOR: ["TVS Motor"],
  ULTRACEMCO: ["UltraTech"],
  VMM: ["Vishal Mega Mart"],
  ZYDUSLIFE: ["Zydus"],
};

/** Other companies whose names contain one of these: their headlines are not this company's. */
const NOT_THIS: Record<string, string[]> = {
  "Bank of India": ["State Bank of India", "Union Bank of India", "Central Bank of India", "Reserve Bank of India"],
  "L&T": ["L&T Finance", "L&T Technology", "L&T Tech"],
  "M&M": ["M&M Financial", "M&M Fin"],
  "Mahindra & Mahindra": ["Mahindra & Mahindra Financial"],
  NMDC: ["NMDC Steel"],
  SBI: ["SBI Life", "SBI Card", "SBI Cards", "SBI Funds", "SBI Mutual", "SBI Securities", "SBI Sec", "SBI Caps"],
};

/** Not news: pages that restate the price every day, and namesakes listed abroad. */
const NOT_NEWS =
  /\b(share|stock) price\b.*\b(today|live|chart|update)\b|market cap\s*[–-]\s*nse|trader analysis|stock forecast|\b(nyse|nasdaq|asx|tsx)\b/i;

const TAIL = /[\s,]+(ltd\.?|limited|company|co\.?|corporation|corpn\.?|\(india\))$/i;

/** The names to search for and to expect in a headline. */
export function pressNames(symbol: string, name: string): string[] {
  const known = PRESS_NAMES[symbol];
  if (known) return known;
  let short = name.trim();
  while (TAIL.test(short)) short = short.replace(TAIL, "");
  // "Kalyan Jewellers India", but not "Coal India" or "Bank of India".
  const dropped = short.replace(/\s+India$/i, "");
  return dropped.includes(" ") && !/\bof$/i.test(dropped) ? [dropped] : [short];
}

export function newsUrl(symbol: string, name: string): string {
  const names = pressNames(symbol, name).map((n) => `"${n}"`).join(" OR ");
  const query = `(${names}) (share OR shares OR stock) when:${SWING_RULE.newsDays}d`;
  return `https://news.google.com/rss/search?${new URLSearchParams({ q: query, hl: "en-IN", gl: "IN", ceid: "IN:en" })}`;
}

const ENTITIES: Record<string, string> = { amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: " " };

function decode(text: string): string {
  return text
    .replace(/^<!\[CDATA\[([\s\S]*)\]\]>$/, "$1")
    .replace(/&(#x[0-9a-f]+|#\d+|[a-z]+);/gi, (whole, code: string) => {
      if (code[0] !== "#") return ENTITIES[code.toLowerCase()] ?? whole;
      const point = code[1].toLowerCase() === "x" ? parseInt(code.slice(2), 16) : Number(code.slice(1));
      return point > 0 && point <= 0x10ffff ? String.fromCodePoint(point) : "";
    })
    .replace(/\s+/g, " ")
    .trim();
}

function tag(item: string, name: string): string {
  return decode(new RegExp(`<${name}[^>]*>([\\s\\S]*?)</${name}>`).exec(item)?.[1] ?? "");
}

function names(headline: string, name: string): boolean {
  const title = (NOT_THIS[name] ?? []).reduce((text, other) => text.replaceAll(other, ""), headline);
  const text = name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return new RegExp(`(?<![\\w&])${text}(?![\\w&])`, name === name.toUpperCase() ? "" : "i").test(title);
}

/** The feed's stories that name the company in their headline, newest first, each story once. */
export function readNews(xml: string, wanted: string[], now: number): SwingNews[] {
  const out: SwingNews[] = [];
  const seen = new Set<string>();
  for (const [, item] of xml.matchAll(/<item>([\s\S]*?)<\/item>/g)) {
    const source = tag(item, "source");
    let title = tag(item, "title");
    if (source && title.endsWith(` - ${source}`)) title = title.slice(0, -source.length - 3);
    const url = tag(item, "link");
    const at = Date.parse(tag(item, "pubDate"));
    const key = title.toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
    if (!key || seen.has(key) || !url.startsWith("https://") || !Number.isFinite(at)) continue;
    if (at < now - SWING_RULE.newsDays * 86_400_000 || NOT_NEWS.test(title) || !wanted.some((name) => names(title, name))) continue;
    seen.add(key);
    out.push({ title, source, url, at });
  }
  return out.sort((a, b) => b.at - a.at).slice(0, SWING_RULE.newsMax);
}

export async function fetchNews(symbol: string, name: string, now = Date.now()): Promise<SwingNews[]> {
  const response = await fetch(newsUrl(symbol, name), {
    headers: { "User-Agent": "Mozilla/5.0 (compatible; feed reader)" },
    signal: AbortSignal.timeout(TIMEOUT_MS),
    cache: "no-store",
  });
  const text = await response.text();
  if (!response.ok || !text.includes("<rss")) throw new Error(`Google News answered ${response.status}`);
  return readNews(text, pressNames(symbol, name), now);
}
