const { chromium } = require("playwright-core"), { spawn } = require("child_process");
const id = n => "00000000-0000-4000-8000-00000000000" + n, w = ms => new Promise(r => setTimeout(r, ms));
(async () => {
  spawn("python3", ["eval/simulador_chat.py", "8765"], { stdio: "inherit" }); spawn("python3", ["eval/simulador_chat.py", "8766", "conectado=no"], { stdio: "inherit" }); await w(2500);
  const b = await chromium.launch({ channel: "chrome" });
  for (const [nombre, ancho, alto, movil] of [["laptop", 1366, 768, false], ["celular", 390, 844, true]]) {
    const p = await (await b.newContext({ viewport: { width: ancho, height: alto }, isMobile: movil, hasTouch: movil, deviceScaleFactor: movil ? 2 : 1, timezoneId: "America/Lima", locale: "es-PE" })).newPage();
    p.on("pageerror", e => console.log("ERROR DE PAGINA", nombre, e.message)); p.on("console", m => m.type() === "error" && console.log("consola", m.text()));
    const abrir = async n => { await p.evaluate(x => openLead("own:" + x), id(n)); await w(900); await p.evaluate(() => document.getElementById("oChatBox").scrollIntoView({ block: "start" })); await w(300); };
    const foto = async t => { await p.screenshot({ path: `${nombre}-${t}.png` }); console.log(nombre, t, "desborde", await p.evaluate(() => { const s = document.querySelector("#sheet .sheet-body"); const L = s.getBoundingClientRect().right; [...s.querySelectorAll("*")].filter(e => e.getBoundingClientRect().right > L + 1).slice(0, 4).forEach(e => window.__x = (window.__x || "") + e.tagName + "#" + e.id + "." + e.className + " "); return [window.__x, s.scrollWidth - s.clientWidth, document.documentElement.scrollWidth - innerWidth]; })); };
    await p.goto("http://localhost:8765"); await w(1200); await p.click('nav.tabs button[data-view="owners"]'); await w(500); await p.screenshot({ path: `${nombre}-0-tablero.png` });
    await abrir(movil ? 6 : 1); await foto(movil ? "6-no-contactar" : "1-falta-permiso");
    await abrir(2); if (!movil) { await foto("2-primer"); await p.click("#oFirst"); await w(1500); await abrir(2); await foto("3-enviado"); }
    else { await foto("2-primer"); }
    await abrir(3); await foto("4-conversacion"); await abrir(4); await foto("5-cerrada");
    if (movil) { await abrir(3); await p.fill("#oText", "Buenas tardes, le confirmo el sábado a las 10"); await p.click("#oSend"); await w(1500); await abrir(3); await foto("7-escribo-yo"); }
    await p.goto("http://localhost:8766"); await w(1200); await p.click('nav.tabs button[data-view="owners"]'); await abrir(2); await foto("8-sin-numero");
  }
  await b.close(); process.exit(0);
})().catch(e => { console.log(e); process.exit(1); });
