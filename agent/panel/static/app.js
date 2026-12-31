// Panel de ejecutivos. Todo el texto se inserta como nodos de texto (nunca HTML).
const app = document.getElementById("app");
let yo = null, vista = "chats", chatActivo = null, reloj = null, turno = 0;
let tokenActivacion = location.hash.startsWith("#activar=") ? location.hash.slice(9) : "";
// Enlace del aviso al ejecutivo: /panel#chat=<telefono>
function leerEnlaceDeChat() {
  const m = location.hash.match(/^#chat=(\d+)$/);
  if (m) { chatActivo = m[1]; vista = "chats"; }
  return Boolean(m);
}
if (leerEnlaceDeChat() || tokenActivacion) history.replaceState(null, "", "/panel");
window.addEventListener("hashchange", () => {
  if (leerEnlaceDeChat()) { history.replaceState(null, "", "/panel"); if (yo) ir("chats"); }
});

function el(tag, attrs = {}, ...hijos) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else if (v !== false && v != null) n.setAttribute(k, v === true ? "" : v);
  }
  n.append(...hijos.filter((h) => h !== null && h !== false && h !== undefined));
  return n;
}

async function api(ruta, metodo = "GET", cuerpo) {
  const r = await fetch("/panel/api" + ruta, {
    method: metodo,
    headers: { "X-Panel": "1", ...(cuerpo ? { "Content-Type": "application/json" } : {}) },
    body: cuerpo ? JSON.stringify(cuerpo) : undefined,
  });
  const datos = await r.json().catch(() => ({}));
  if (!r.ok) {
    if (r.status === 401 && yo) { yo = null; pantallaAcceso(); }
    throw new Error(typeof datos.detail === "string" ? datos.detail : "Revisa los datos");
  }
  return datos;
}

const fecha = (iso) => iso ? new Date(iso).toLocaleString("es-MX", { dateStyle: "short", timeStyle: "short" }) : "";

function pantallaAcceso() {
  clearInterval(reloj);
  const activando = Boolean(tokenActivacion);
  const email = el("input", { type: "email", placeholder: "Correo", autocomplete: "username", required: true });
  const clave = el("input", { type: "password", placeholder: activando ? "Nueva contraseña (mínimo 10)" : "Contraseña",
    autocomplete: activando ? "new-password" : "current-password", required: true });
  const error = el("p", { class: "error" });
  const llave = el("input", { type: "password", placeholder: "Llave de administrador" });
  const primera = el("button", { type: "button", class: "suave", onclick: () => {
    if (!llave.value) { llave.hidden = false; llave.focus(); return; }
    tokenActivacion = llave.value; pantallaAcceso();
  } }, "Primer acceso del administrador");
  llave.hidden = true;
  app.replaceChildren(el("form", { class: "acceso", onsubmit: async (e) => {
    e.preventDefault();
    try {
      if (activando) await api("/activar", "POST", { token: tokenActivacion, clave: clave.value });
      else await api("/entrar", "POST", { email: email.value, clave: clave.value });
      tokenActivacion = "";
      iniciar();
    } catch (x) { error.textContent = x.message; }
  } },
    el("h2", {}, "Crecimiento Plus"),
    el("p", {}, activando ? "Crea tu contraseña" : "Acceso para ejecutivos"),
    activando ? null : email, clave, error,
    el("button", { type: "submit" }, activando ? "Guardar y entrar" : "Entrar"),
    activando ? el("button", { type: "button", class: "suave", onclick: () => { tokenActivacion = ""; pantallaAcceso(); } }, "Volver") : llave,
    activando ? null : primera));
}

function marco(contenido) {
  const pestana = (id, texto) => el("button", { class: vista === id ? "activo" : "", onclick: () => ir(id) }, texto);
  app.replaceChildren(
    el("nav", {}, el("strong", {}, "Crecimiento Plus"), pestana("chats", "Chats"), pestana("leads", "Leads"),
      yo.rol === "admin" ? pestana("accesos", "Accesos") : null,
      el("button", { onclick: async () => { await api("/salir", "POST"); yo = null; pantallaAcceso(); } }, "Salir")),
    contenido);
}

function ir(nueva) {
  vista = nueva; turno++;
  clearInterval(reloj);
  ({ chats: vistaChats, leads: vistaLeads, accesos: vistaAccesos })[vista]();
}

function vistaChats() {
  const lista = el("aside", { class: "lista" });
  const cabecera = el("div", { class: "cabecera" });
  const mensajes = el("div", { class: "mensajes" });
  const aviso = el("div", { class: "aviso" });
  const texto = el("textarea", { rows: 2, maxlength: 4000, placeholder: "Escribe como Crecimiento Plus…" });
  const boton = el("button", { type: "submit" }, "Enviar");
  const formulario = el("form", { class: "enviar", onsubmit: async (e) => {
    e.preventDefault();
    const destino = chatActivo, valor = texto.value.trim();
    if (!destino || !valor) return;
    boton.disabled = true;
    try { await api(`/chats/${destino}/mensajes`, "POST", { texto: valor }); texto.value = ""; await refrescar(); }
    catch (x) { alerta(x.message); }
    boton.disabled = false;
  } }, texto, boton);
  const retomar = el("button", { onclick: async () => {
    retomar.disabled = true;
    try { await api(`/chats/${chatActivo}/retomar`, "POST"); await refrescar(); }
    catch (x) { alerta(x.message); }
    retomar.disabled = false;
  } }, "Enviar plantilla para retomar");
  retomar.hidden = true;
  const hilo = el("section", { class: "hilo" }, cabecera, mensajes, aviso, retomar, formulario);
  const rejilla = el("div", { class: "chats" }, lista, hilo);
  let ultimo = "", fallo = "";
  const alerta = (t) => { fallo = t; aviso.textContent = t; aviso.hidden = false; };
  cabecera.hidden = aviso.hidden = formulario.hidden = true;
  marco(rejilla);
  const miTurno = turno;

  function abrir(telefono) {
    chatActivo = telefono; ultimo = ""; fallo = ""; texto.value = "";
    cabecera.hidden = aviso.hidden = formulario.hidden = retomar.hidden = true;
    mensajes.replaceChildren();
    rejilla.classList.toggle("abierto", Boolean(telefono));
    refrescar();
  }

  async function refrescar() {
    const chats = await api("/chats").catch(() => null);
    if (!chats || miTurno !== turno) return;
    lista.replaceChildren(...(chats.length ? chats.map((c) =>
      el("div", { class: "item" + (c.telefono === chatActivo ? " activo" : ""), onclick: () => abrir(c.telefono) },
        el("strong", {}, c.nombre || "+" + c.telefono), " ",
        c.sin_responder ? el("span", { class: "etiqueta urgente" }, "Sin responder")
          : c.ia_pausada ? el("span", { class: "etiqueta pausa" }, "IA en pausa") : null,
        el("small", {}, [fecha(c.actualizado_en), c.ejecutivo].filter(Boolean).join(" · "))))
      : [el("p", { class: "vacio" }, "Todavía no hay chats.")]));
    const pedido = chatActivo;
    if (!pedido) return;
    const d = await api(`/chats/${pedido}`).catch(() => null);
    if (miTurno !== turno || pedido !== chatActivo) return;
    if (!d) { abrir(null); return; }  // reasignado: ya no tiene acceso
    cabecera.hidden = formulario.hidden = false;
    cabecera.replaceChildren(
      el("button", { class: "suave volver", onclick: () => abrir(null) }, "←"),
      el("div", {}, el("strong", {}, d.nombre || "+" + d.telefono),
        el("span", { class: "meta" }, ["+" + d.telefono, ...d.leads.map((l) => `${l.producto} (${l.temperatura}) · ${l.ejecutivo}`)].join(" · "))),
      el("button", { class: "suave", onclick: async () => {
        try { await api(`/chats/${pedido}/pausa`, "POST", { pausada: !d.ia_pausada }); refrescar(); }
        catch (x) { alerta(x.message); }
      } }, d.ia_pausada ? "Reactivar IA" : "Pausar IA"),
      d.autorizacion.estado === "aceptada"
        ? el("span", { class: "etiqueta" }, "Datos: autorizado " + fecha(d.autorizacion.fecha))
        : d.autorizacion.estado === "pendiente"
          ? el("span", { class: "etiqueta pausa" }, "Autorización pendiente") : "",
      d.autorizacion.estado !== "aceptada" && d.ventana_abierta ? el("button", { class: "suave", onclick: async (e) => {
        e.target.disabled = true;
        try { await api(`/chats/${pedido}/pedir-autorizacion`, "POST"); await refrescar(); }
        catch (x) { alerta(x.message); e.target.disabled = false; }
      } }, "Pedir autorización") : "",
      d.documentos.activo && d.ventana_abierta ? el("button", { class: "suave", onclick: async () => {
        try {
          const r = await api(`/chats/${pedido}/enlace-documentos`, "POST");
          if (pedido === chatActivo) texto.value = r.texto;  // se revisa antes de enviar
        } catch (x) { alerta(x.message); }
      } }, "Pedir documentos") : "",
      d.documentos.carpeta ? el("a", { href: d.documentos.carpeta, target: "_blank", rel: "noopener noreferrer" },
        `Carpeta en Drive (${d.documentos.total})`) : "");
    const huella = JSON.stringify(d.mensajes.map((m) => m.id));
    if (huella !== ultimo) {
      ultimo = huella;
      mensajes.replaceChildren(...d.mensajes.map((m) => el("div", { class: `msg ${m.role}${m.autor ? " persona" : ""}` },
        m.texto,
        m.adjunto ? el("div", {}, el("a", { href: `/panel/api/adjuntos/${m.id}`, target: "_blank", rel: "noopener" }, "Abrir archivo")) : null,
        el("span", { class: "meta" }, [m.role === "user" ? "Cliente" : (m.autor || "IA"), fecha(m.fecha)].join(" · ")))));
      mensajes.scrollTop = mensajes.scrollHeight;
    }
    texto.disabled = boton.disabled = !d.ventana_abierta;
    retomar.hidden = d.ventana_abierta || !d.puede_retomar;
    const nota = fallo || (!d.ventana_abierta
      ? "Pasaron más de 24 horas desde el último mensaje del cliente: WhatsApp no permite texto libre."
      : d.ia_pausada ? "La IA está en pausa: el cliente solo recibe lo que escribas aquí."
      : "Al enviar un mensaje, la IA se pausa en este chat.");
    aviso.textContent = nota; aviso.hidden = false;
  }

  if (chatActivo) rejilla.classList.add("abierto");
  refrescar();
  reloj = setInterval(refrescar, 5000);
}

async function vistaLeads() {
  const pagina = el("div", { class: "pagina" }, el("p", {}, "Cargando…"));
  marco(pagina);
  const miTurno = turno;
  const lista = await api("/leads").catch(() => null);
  if (!lista || miTurno !== turno) return;
  pagina.replaceChildren(...(lista.length ? lista.map((l) => el("article", { class: "tarjeta" },
    el("div", { class: "fila" }, el("strong", {}, `#${l.id} ${l.nombre || "Sin nombre"}`),
      el("span", { class: "etiqueta" }, l.producto), el("span", { class: "etiqueta" }, l.temperatura),
      el("span", { class: "etiqueta" }, l.estado), l.fuera_de_zona ? el("span", { class: "etiqueta pausa" }, "Fuera de zona") : null),
    el("span", { class: "meta" }, [fecha(l.creado_en), l.ciudad, l.ejecutivo, l.urgencia].filter(Boolean).join(" · ")),
    el("p", {}, l.resumen),
    el("span", { class: "meta" }, Object.entries(l.datos).map(([k, v]) => `${k.replaceAll("_", " ")}: ${v}`).join("; ")),
    el("div", { class: "fila" },
      el("button", { class: "suave", onclick: () => { chatActivo = l.telefono; ir("chats"); } }, "Ver chat"),
      l.estado === "atendido" ? null : el("button", { onclick: async () => { await api(`/leads/${l.id}/atendido`, "POST"); ir("leads"); } }, "Marcar atendido"))))
    : [el("p", { class: "vacio" }, "Todavía no hay leads.")]));
}

async function descargarRespaldo(boton, error) {
  boton.disabled = true; error.textContent = "";
  try {
    const r = await fetch("/panel/api/respaldo", { method: "POST", headers: { "X-Panel": "1" } });
    if (!r.ok) throw new Error();
    const nombre = /filename="([^"]+)"/.exec(r.headers.get("Content-Disposition") || "");
    const url = URL.createObjectURL(await r.blob());
    const a = el("a", { href: url, download: nombre ? nombre[1] : "respaldo.json" });
    document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 60000);
  } catch { error.textContent = "No se pudo descargar el respaldo. Vuelve a entrar e inténtalo otra vez."; }
  boton.disabled = false;
}

function tarjetaRespaldo() {
  const error = el("p", { class: "error" });
  return el("div", { class: "tarjeta" }, el("strong", {}, "Respaldo de la base"),
    el("p", {}, "Contiene datos de clientes: guárdalo solo en una computadora con disco cifrado."),
    el("button", { type: "button", onclick: (e) => descargarRespaldo(e.currentTarget, error) }, "Descargar respaldo"),
    error);
}

async function vistaAccesos(enlace = "", para = "") {
  const pagina = el("div", { class: "pagina" });
  marco(pagina);
  const miTurno = turno;
  const d = await api("/usuarios").catch(() => null);
  if (!d || miTurno !== turno) return;
  const email = el("input", { type: "email", placeholder: "Correo", required: true });
  const nombre = el("input", { placeholder: "Nombre" });
  const rol = el("select", {}, el("option", { value: "ejecutivo" }, "Ejecutivo"), el("option", { value: "admin" }, "Administrador"));
  const ejecutivo = el("select", {}, el("option", { value: "" }, "Sin ejecutivo ligado"),
    ...d.ejecutivos.map((e) => el("option", { value: e.id }, e.nombre)));
  const error = el("p", { class: "error" });
  const invitar = async (datos) => {
    try {
      const r = await api("/usuarios", "POST", datos);
      vistaAccesos(`${location.origin}/panel#activar=${r.token}`, datos.email);
    } catch (x) { error.textContent = x.message; }
  };
  pagina.replaceChildren(
    enlace ? el("div", { class: "tarjeta" }, el("strong", {}, `Enlace para ${para}`),
      el("p", {}, "Envíaselo solo a esa persona. Sirve una vez y vence en 48 horas."),
      el("input", { value: enlace, readonly: true, onclick: (e) => e.target.select() })) : "",
    el("form", { class: "tarjeta fila", onsubmit: (e) => {
      e.preventDefault();
      invitar({ email: email.value, nombre: nombre.value, rol: rol.value, ejecutivo_id: ejecutivo.value || null });
    } }, email, nombre, rol, ejecutivo, el("button", { type: "submit" }, "Autorizar y crear enlace"), error),
    ...d.usuarios.map((u) => el("div", { class: "tarjeta fila" },
      el("strong", {}, u.email),
      el("span", { class: "etiqueta" }, u.rol),
      el("span", { class: "etiqueta" }, !u.activo ? "Desactivado" : u.activado ? "Activo" : "Sin activar"),
      u.email === yo.email ? null : el("button", { class: "suave", onclick: () => invitar(u) }, "Nuevo enlace"),
      u.email === yo.email ? null : el("button", { class: "suave", onclick: async () => {
        await api(`/usuarios/${encodeURIComponent(u.email)}`, "PATCH", { activo: !u.activo }); vistaAccesos();
      } }, u.activo ? "Desactivar" : "Reactivar"))),
    tarjetaRespaldo());
}

async function iniciar() {
  if (tokenActivacion) return pantallaAcceso();
  try { yo = await api("/yo"); ir(vista); }
  catch { pantallaAcceso(); }
}
iniciar();
