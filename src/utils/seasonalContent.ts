export interface SeasonalContent {
  key: string;
  eyebrow: string;
  title: string;
  subtitle: string;
  siteNote: string;
  image?: string;
  overlayClass: string;
}

const image = (name: string) => `/brand/seasonal/${name}`;

function lesothoDateParts(now: Date): { year: number; month: number; day: number } {
  const parts = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Africa/Maseru",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(now);
  const value = (type: Intl.DateTimeFormatPartTypes) => Number(parts.find((part) => part.type === type)?.value);
  return { year: value("year"), month: value("month"), day: value("day") };
}

function dayNumber(year: number, month: number, day: number): number {
  return Date.UTC(year, month - 1, day) / 86_400_000;
}

function easterSunday(year: number): { month: number; day: number } {
  const a = year % 19;
  const b = Math.floor(year / 100);
  const c = year % 100;
  const d = Math.floor(b / 4);
  const e = b % 4;
  const f = Math.floor((b + 8) / 25);
  const g = Math.floor((b - f + 1) / 3);
  const h = (19 * a + b - d - g + 15) % 30;
  const i = Math.floor(c / 4);
  const k = c % 4;
  const l = (32 + 2 * e + 2 * i - h - k) % 7;
  const m = Math.floor((a + 11 * h + 22 * l) / 451);
  const month = Math.floor((h + l - 7 * m + 114) / 31);
  const day = ((h + l - 7 * m + 114) % 31) + 1;
  return { month, day };
}

function seasonalRange(
  current: number,
  year: number,
  month: number,
  day: number,
  startOffset: number,
  endOffset: number,
): boolean {
  const center = dayNumber(year, month, day);
  return current >= center + startOffset && current <= center + endOffset;
}

const civicOverlay = "bg-gradient-to-r from-[#15244b]/85 via-[#253d70]/65 to-[#6d52a2]/25";

export function getSeasonalContent(now: Date = new Date()): SeasonalContent | null {
  const { year, month, day } = lesothoDateParts(now);
  const today = dayNumber(year, month, day);

  // Christmas takes the lead first; New Year follows immediately afterwards.
  if (today >= dayNumber(year, 12, 20) && today <= dayNumber(year, 12, 27)) {
    return {
      key: "christmas",
      eyebrow: "Christmas · Season of sharing",
      title: "Warm Christmas wishes",
      subtitle: "May your Christmas bring peace, joy and time with the people who matter. Thank you for standing with Citizen Bank as we prepare for our next chapter.",
      siteNote: "Thank you for your support this season. Citizen Bank remains pre-licensing; no banking licence has yet been granted.",
      image: image("citizen-bank-christmas.jpg"),
      overlayClass: "bg-gradient-to-r from-[#25143d]/85 via-[#48285e]/65 to-[#b55a55]/25",
    };
  }

  if ((month === 12 && day >= 28) || (month === 1 && day <= 3)) {
    return {
      key: "new-year",
      eyebrow: "A new year · New possibilities",
      title: "Here’s to a hopeful year ahead",
      subtitle: "May the year ahead bring fresh ideas, steady progress and more moments worth sharing. Thank you for being part of the Citizen Bank community.",
      siteNote: "We enter the year focused on responsible progress as we continue our pre-licensing journey.",
      image: image("citizen-bank-new-year.jpg"),
      overlayClass: "bg-gradient-to-r from-[#102748]/85 via-[#234667]/60 to-[#d3894f]/25",
    };
  }

  const easter = easterSunday(year);
  const goodFriday = dayNumber(year, easter.month, easter.day) - 2;
  if (today >= goodFriday - 1 && today <= goodFriday + 3) {
    return {
      key: "easter",
      eyebrow: "Easter · A time to renew",
      title: "Wishing you a peaceful Easter",
      subtitle: "May this season bring space to rest, reflect and reconnect with the people you care about.",
      siteNote: "Thank you for the support and encouragement you share with our community.",
      image: image("citizen-bank-easter.jpg"),
      overlayClass: "bg-gradient-to-r from-[#304456]/85 via-[#526b74]/60 to-[#d89d69]/25",
    };
  }

  const fixedSeasons: Array<{ month: number; day: number; start: number; end: number; content: SeasonalContent }> = [
    {
      month: 3, day: 11, start: -1, end: 1,
      content: {
        key: "moshoeshoe-day", eyebrow: "Moshoeshoe’s Day · Unity and leadership",
        title: "Honouring a legacy of unity",
        subtitle: "Today we celebrate the leadership, courage and community spirit that continue to shape Lesotho.",
        siteNote: "Wishing you a meaningful Moshoeshoe’s Day from the Citizen Bank team.", overlayClass: civicOverlay,
      },
    },
    {
      month: 4, day: 27, start: -1, end: 1,
      content: {
        key: "freedom-day", eyebrow: "Freedom Day · South Africa",
        title: "Celebrating freedom and possibility",
        subtitle: "May today remind us of the opportunities created when people move forward together.",
        siteNote: "Warm Freedom Day wishes to our South African community.", overlayClass: civicOverlay,
      },
    },
    {
      month: 5, day: 25, start: -1, end: 1,
      content: {
        key: "africa-day", eyebrow: "Africa Day · Shared possibilities",
        title: "Celebrating Africa’s ideas and people",
        subtitle: "Today we celebrate the creativity, resilience and promise found across our continent.",
        siteNote: "Thank you for helping us work toward a more inclusive financial future.", overlayClass: civicOverlay,
      },
    },
    {
      month: 9, day: 24, start: -1, end: 1,
      content: {
        key: "heritage-day", eyebrow: "Heritage Day · South Africa",
        title: "Celebrating the stories we share",
        subtitle: "May today bring pride in the people, cultures and traditions that make our communities stronger.",
        siteNote: "Wishing you a joyful Heritage Day.", overlayClass: civicOverlay,
      },
    },
    {
      month: 10, day: 4, start: -1, end: 1,
      content: {
        key: "lesotho-independence-day", eyebrow: "Lesotho Independence Day · 4 October",
        title: "Honouring Lesotho’s journey",
        subtitle: "Today we celebrate the people, heritage and hopeful future of the Kingdom of Lesotho.",
        siteNote: "Wishing our Lesotho community a proud and meaningful Independence Day.", overlayClass: civicOverlay,
      },
    },
  ];

  const selected = fixedSeasons.find((season) => seasonalRange(today, year, season.month, season.day, season.start, season.end));
  return selected?.content ?? null;
}
