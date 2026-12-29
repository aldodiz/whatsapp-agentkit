// Carga de documentos. Todo el texto se inserta con textContent (nunca HTML).
const $ = (id) => document.getElementById(id);
// El secreto queda en "#": sobrevive a recargar la pagina y no se envia al servidor en la direccion
let token = location.hash.slice(1);
window.addEventListener("hashchange", () => location.reload());

async function iniciar() {
  const r = await fetch("/documentos/api/estado", { headers: { "X-Enlace": token } }).catch(() => null);
  const d = r ? await r.json().catch(() => ({})) : {};
  if (!r || !r.ok) { $("saludo").textContent = d.detail || "No se pudo abrir el enlace. Revisa tu conexión."; return; }
  $("saludo").textContent = `Hola ${d.nombre}`.trim() + ", sube aquí tus documentos. Solo los ve nuestro equipo.";
  $("tipo").replaceChildren(new Option("Elige una opción", ""),
    ...Object.entries(d.tipos).map(([v, t]) => new Option(t, v)));
  $("forma").hidden = false;
}

function renglon(texto) {
  const li = document.createElement("li");
  li.textContent = texto;
  $("lista").append(li);
  return li;
}

$("forma").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("enviar").disabled = true;
  for (const f of $("archivo").files) {
    const li = renglon(`${f.name}: enviando…`);
    let resultado = "recibido ✓", clase = "bien";
    if (f.size > 10 * 1024 * 1024) { resultado = "pesa más de 10 MB"; clase = "mal"; }
    else {
      const r = await fetch("/documentos/api/subir", {
        method: "POST", body: f,
        headers: { "X-Enlace": token, "X-Tipo": $("tipo").value, "X-Autorizo": "1",
          "X-Nombre": encodeURIComponent(f.name), "Content-Type": "application/octet-stream" },
      }).catch(() => null);
      if (!r || !r.ok) {
        const d = r ? await r.json().catch(() => ({})) : {};
        resultado = d.detail || "no se pudo enviar"; clase = "mal";
      }
    }
    li.textContent = `${f.name}: ${resultado}`;
    li.className = clase;
  }
  $("archivo").value = ""; $("tipo").value = "";
  $("enviar").disabled = false;
});
iniciar();
