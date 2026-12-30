// Where the page stands open, and the way to a place that keeps her lists. A browser keeps them by window: what was made inside a chat program is not in the
// phone's browser, and what lies in a tab of an iPhone is cleared after seven days of use without a visit and is not in the icon on its home screen. So she is
// led on before the first list and not after it. Pure. README.md beside this file says what was read and what no phone has shown yet.
const CHAT = /KAKAOTALK|FBA[NV]|Instagram|\bLine\/|; wv\)/, IPHONE = /iPhone|iPod/;
export const iphone = ua => IPHONE.test(ua);
// alone: opened from the home screen, without the bars of a browser -> 'chat' | 'tab' (of an iPhone) | 'home' (nothing to say). A window inside an app of an iPhone does not call itself Safari
export const place = (ua, alone) => alone ? 'home' : CHAT.test(ua) || (iphone(ua) && !/Safari\//.test(ua)) ? 'chat' : iphone(ua) ? 'tab' : 'home';
// the address that asks the chat program to hand the page to the phone's browser; null: no such address is known, her hand has to do it
export const out = (ua, url) => /KAKAOTALK/.test(ua) ? 'kakaotalk://web/openExternal?url=' + encodeURIComponent(url) : /Android/.test(ua) ? url.replace(/^https?:/, 'intent:') + '#Intent;scheme=https;end' : null;
