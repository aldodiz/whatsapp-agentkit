// Carga de documentos. Todo el texto se inserta con textContent (nunca HTML).
const $ = (id) => document.getElementById(id);
// El secreto queda en "#": sobrevive a recargar la pagina y no se envia al servidor en la direccion
const token = location.hash.slice(1);
window.addEventListener("hashchange", () => location.reload());

const MAXIMO = 10 * 1024 * 1024;
let cola = [];      // archivos por enviar: {f, error, barra, estado}
let recibidos = []; // nombres ya guardados
let enviando = false;

async function iniciar() {
  const r = await fetch("/documentos/api/estado", { headers: { "X-Enlace": token } }).catch(() => null);
  const d = r ? await r.json().catch(() => ({})) : {};
  if (!r || !r.ok) { $("saludo").textContent = d.detail || "No se pudo abrir el enlace. Revisa tu conexión."; return; }
  $("saludo").textContent = `Hola ${d.nombre}`.trim() + ", adjunta tus documentos y pulsa Enviar. Solo los ve nuestro equipo.";
  $("forma").hidden = false;
}

function crear(etiqueta, clase, texto) {
  const e = document.createElement(etiqueta);
  if (clase) e.className = clase;
  if (texto) e.textContent = texto;
  return e;
}

const peso = (n) => n < 1048576 ? `${Math.max(1, Math.round(n / 1024))} KB` : `${(n / 1048576).toFixed(1)} MB`;

function pintar() {
  $("lista").replaceChildren(...cola.map((a) => {
    const li = crear("li", a.error ? "mal" : "");
    const quitar = crear("button", "quitar", "✕");
    quitar.type = "button";
    quitar.disabled = enviando;
    quitar.setAttribute("aria-label", `Quitar ${a.f.name}`);
    quitar.addEventListener("click", () => { cola = cola.filter((x) => x !== a); pintar(); });
    a.estado = crear("span", "detalle", a.error || peso(a.f.size));
    a.barra = crear("progress");
    a.barra.max = 1;
    a.barra.hidden = true;
    li.append(crear("span", "nombre", a.f.name), quitar, a.estado, a.barra);
    return li;
  }));
  const n = cola.filter((a) => a.f.size <= MAXIMO).length;
  const reintento = cola.some((a) => a.error && a.f.size <= MAXIMO);
  $("enviar").disabled = enviando || n === 0;
  $("enviar").textContent = reintento ? "Reintentar" : n > 1 ? `Enviar ${n} archivos` : "Enviar";
}

$("agregar").addEventListener("click", () => $("archivo").click());
$("otro").addEventListener("click", () => {
  recibidos = [];
  $("listo").hidden = true; $("saludo").hidden = false; $("forma").hidden = false;
});

$("archivo").addEventListener("change", () => {
  for (const f of $("archivo").files) {
    if (cola.some((a) => a.f.name === f.name && a.f.size === f.size)) continue;
    cola.push({ f, error: f.size > MAXIMO ? "Pesa más de 10 MB: quítalo o manda uno más ligero." : "" });
  }
  $("archivo").value = "";
  $("aviso").textContent = "";
  pintar();
});

// XMLHttpRequest porque fetch no informa el avance de la subida
function subir(a) {
  return new Promise((listo) => {
    const x = new XMLHttpRequest();
    x.open("POST", "/documentos/api/subir");
    x.setRequestHeader("X-Enlace", token);
    x.setRequestHeader("X-Autorizo", "1");
    x.setRequestHeader("X-Nombre", encodeURIComponent(a.f.name));
    x.setRequestHeader("Content-Type", "application/octet-stream");
    x.timeout = 120000;
    x.upload.onprogress = (e) => {
      if (!e.lengthComputable) return;
      a.barra.value = e.loaded / e.total;
      a.estado.textContent = e.loaded < e.total ? "Enviando…" : "Guardando…";
    };
    x.onload = () => {
      if (x.status === 200) return listo("");
      let detalle = "";
      try { detalle = JSON.parse(x.responseText).detail; } catch { /* respuesta sin detalle */ }
      listo(typeof detalle === "string" && detalle ? detalle : "No se pudo enviar. Inténtalo de nuevo.");
    };
    x.onerror = x.ontimeout = () => listo("Sin conexión. Revisa tu internet e inténtalo de nuevo.");
    x.send(a.f);
  });
}

$("forma").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (enviando) return;
  const tanda = cola.filter((a) => a.f.size <= MAXIMO);
  if (!tanda.length) return;
  enviando = true;
  tanda.forEach((a) => { a.error = ""; });
  pintar();
  $("agregar").disabled = true;
  for (const [i, a] of tanda.entries()) {
    $("enviar").textContent = `Enviando ${i + 1} de ${tanda.length}…`;
    $("aviso").textContent = "No cierres esta página.";
    a.barra.hidden = false;
    a.estado.textContent = "Enviando…";
    a.error = await subir(a);
    a.barra.hidden = true;
    a.estado.textContent = a.error || "Recibido ✓";
    a.estado.parentElement.className = a.error ? "mal" : "bien";
    if (!a.error) recibidos.push(a.f.name);
  }
  enviando = false;
  $("agregar").disabled = false;
  cola = cola.filter((a) => !recibidos.includes(a.f.name));
  pintar();
  if (cola.length) {
    $("aviso").textContent = (recibidos.length ? `Recibimos ${recibidos.length}. ` : "") + "Revisa los archivos marcados en rojo.";
    return;
  }
  $("aviso").textContent = "";
  $("resumen").textContent = recibidos.length === 1 ? "Se envió 1 archivo:" : `Se enviaron ${recibidos.length} archivos:`;
  $("recibidos").replaceChildren(...recibidos.map((n) => crear("li", "bien", `✓ ${n}`)));
  $("forma").hidden = true; $("saludo").hidden = true; $("listo").hidden = false;
  window.scrollTo(0, 0);
  $("listo").querySelector("h2").focus();
});

window.addEventListener("beforeunload", (e) => { if (enviando) e.preventDefault(); });
iniciar();
