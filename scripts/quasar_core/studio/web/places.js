// What the browser keeps of each address until the person is back, also after it dropped the page:
// how far it was scrolled and the text typed there that wasn't sent.

const STORE = "quasar-studio-places";
const MOST = 100;   // addresses kept for their scroll position alone

export const currentAddress = () => location.hash || "#/inbox";

function places() {
  try {
    const kept = JSON.parse(localStorage.getItem(STORE));
    return kept && typeof kept === "object" ? kept : {};
  } catch {
    return {};
  }
}

const placeAt = (kept, address) => ({ scroll: Number(kept[address]?.scroll) || 0, texts: { ...kept[address]?.texts } });

function change(address, alter) {
  const kept = places();
  const place = placeAt(kept, address);
  alter(place);
  delete kept[address];
  const hasText = (p) => Object.keys(p?.texts ?? {}).length > 0;
  if (place.scroll || hasText(place)) kept[address] = place;   // the last one is the newest
  const textless = Object.keys(kept).filter((a) => !hasText(kept[a]));
  for (const old of textless.slice(0, -MOST)) delete kept[old];
  localStorage.setItem(STORE, JSON.stringify(kept));
}

export const keptScroll = (address) => placeAt(places(), address).scroll;

export const keepScroll = (address, scroll) => change(address, (place) => { place.scroll = scroll; });

// The texts kept at an address, by name.
export const keptTexts = (address) => placeAt(places(), address).texts;

// Keep a text under a name at an address, or forget it when it is empty.
export const setText = (name, text, address) => change(address, ({ texts }) => {
  if (text) texts[name] = text;
  else delete texts[name];
});

// Keep what is typed in `field`, under a name that no other field at the address has, and put
// back what was typed before. Call the returned function once the text is sent.
export function keepText(field, name, address = currentAddress()) {
  const text = keptTexts(address)[name];
  if (typeof text === "string") field.value = text;
  field.addEventListener("input", () => setText(name, field.value, address));
  return () => setText(name, "", address);
}

export const forgetPlaces = () => localStorage.removeItem(STORE);
