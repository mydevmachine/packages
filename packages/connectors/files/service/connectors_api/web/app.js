"use strict";

const API = "/api/v1";
const STATUS = {
  connected: "Connected",
  needs_auth: "Needs auth",
  needs_configuration: "Needs configuration",
  error: "Error",
};
const state = { tab: "connections", origin: "", search: "", connections: [], setup: [], groups: [] };
const app = document.getElementById("app");
const layer = document.getElementById("layer");

function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") el.className = value;
    else if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else if (key === "value") el.value = value;
    else if (key === "checked" || key === "disabled" || key === "selected") el[key] = true;
    else el.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    el.append(child.nodeType ? child : document.createTextNode(String(child)));
  }
  return el;
}

class Refused extends Error {
  constructor(status, kind, message) {
    super(message);
    this.status = status;
    this.kind = kind;
  }
}

async function call(method, path, body) {
  const options = { method, headers: { "X-Connectors": "1" }, credentials: "same-origin" };
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const response = await fetch(API + path, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = data.error || {};
    throw new Refused(response.status, error.kind || "error", error.message || "The request failed.");
  }
  return data;
}

function toast(message) {
  const el = document.getElementById("toast");
  el.textContent = message;
  el.classList.add("show");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => el.classList.remove("show"), 2200);
}

async function attempt(work, done) {
  try {
    const result = await work();
    if (done) toast(done);
    return result;
  } catch (err) {
    if (err instanceof Refused && err.status === 401) return signIn();
    toast(err.message);
    return null;
  }
}

async function copy(text, what) {
  try {
    await navigator.clipboard.writeText(text);
  } catch (err) {
    const area = h("textarea", { value: text });
    document.body.append(area);
    area.select();
    document.execCommand("copy");
    area.remove();
  }
  toast((what || "Copied") + " copied");
}

function tile(icon, name) {
  const el = h("span", { class: "tile" }, (icon && icon.text) || (name || "?").slice(0, 2));
  if (icon && /^#[0-9a-fA-F]{6}$/.test(icon.color || "")) el.style.background = icon.color;
  return el;
}

function statusOf(status) {
  return h("span", { class: "status" }, h("span", { class: "dot " + status }), STATUS[status] || status);
}

function codeBlock(text, what) {
  return h("div", { class: "row" },
    h("pre", { class: "code" }, text),
    h("button", { class: "button small", onclick: () => copy(text, what) }, "Copy"));
}

function closeLayer() {
  layer.replaceChildren();
}

function open(kind, ...children) {
  const scrim = h("div", { class: "scrim" + (kind === "dialog" ? " center" : "") },
    h("div", { class: kind, role: "dialog", "aria-modal": "true" }, children));
  scrim.addEventListener("mousedown", (event) => {
    if (event.target === scrim) closeLayer();
  });
  layer.replaceChildren(scrim);
}

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") closeLayer();
});

function signIn(message) {
  closeLayer();
  const input = h("input", { class: "field", maxlength: "9", autocomplete: "off", autofocus: true, "aria-label": "Sign-in code" });
  const note = h("p", { class: "muted" }, message || "");
  const form = h("form", { class: "signin card stack", onsubmit: async (event) => {
    event.preventDefault();
    try {
      await call("POST", "/session", { code: input.value });
      start();
    } catch (err) {
      note.textContent = err.message;
    }
  } },
    h("h1", {}, "Connectors"),
    h("p", {}, "Type the sign-in code. Get one on your computer with:"),
    h("pre", { class: "code" }, "devmachine connectors open"),
    input, note,
    h("button", { class: "button primary" }, "Sign in"));
  app.replaceChildren(form);
  input.focus();
}

async function load() {
  const [connections, setup, groups] = await Promise.all([
    call("GET", "/connections"), call("GET", "/setup"), call("GET", "/groups")]);
  state.connections = connections.connections;
  state.setup = setup.setup;
  state.groups = groups.groups;
}

async function reload() {
  await attempt(load);
  render();
}

function render() {
  const waiting = state.setup.filter((entry) => !entry.complete).length;
  const tab = (id, label, badge) => h("button", {
    class: "tab", role: "tab", "aria-selected": String(state.tab === id),
    onclick: () => { state.tab = id; history.replaceState(null, "", "#tab=" + id); render(); },
  }, label, badge ? h("span", { class: "badge" }, badge) : null);
  const views = { connections: connectionsView, setup: setupView, groups: groupsView };
  app.replaceChildren(h("div", { class: "page" },
    h("div", { class: "top" },
      h("h1", {}, "Connectors"), h("span", { class: "spacer" }),
      state.tab === "groups"
        ? h("button", { class: "button primary", onclick: newGroup }, "New group")
        : h("button", { class: "button primary", onclick: connectDialog }, "Connect")),
    h("div", { class: "tabs", role: "tablist" },
      tab("connections", "Connections"), tab("setup", "Needs configuration", waiting), tab("groups", "Groups")),
    views[state.tab]()));
}

function connectionsView() {
  const words = state.search.toLowerCase().split(/\s+/).filter(Boolean);
  const rows = state.connections.filter((row) => {
    const hay = [row.name, row.title, row.catalog || ""].join(" ").toLowerCase();
    return (!state.origin || row.origin === state.origin) && words.every((word) => hay.includes(word));
  });
  const origin = (value, label) => h("button", {
    "aria-pressed": String(state.origin === value), onclick: () => { state.origin = value; render(); },
  }, label);
  const search = h("input", { class: "field", type: "search", placeholder: "Search connections", value: state.search,
    oninput: (event) => {
      state.search = event.target.value;
      list.replaceChildren(...listOf());
    } });
  const listOf = () => {
    const now = state.search.toLowerCase().split(/\s+/).filter(Boolean);
    const shown = state.connections.filter((row) => {
      const hay = [row.name, row.title, row.catalog || ""].join(" ").toLowerCase();
      return (!state.origin || row.origin === state.origin) && now.every((word) => hay.includes(word));
    });
    if (!shown.length) {
      return [h("div", { class: "empty" }, state.connections.length
        ? "No connection matches." : "No connections yet. Press Connect to add the first one.")];
    }
    return shown.map(connectionRow);
  };
  const list = h("div", { class: "list" }, rows.length ? rows.map(connectionRow) : listOf());
  return h("div", { class: "stack" },
    h("div", { class: "row" }, search,
      h("div", { class: "segmented" }, origin("", "All"), origin("catalog", "Catalog"), origin("custom", "Custom"))),
    list);
}

function connectionRow(row) {
  return h("button", { class: "item", onclick: () => connectionPanel(row.name) },
    tile(row.icon, row.title),
    h("div", { class: "spacer" },
      h("div", { class: "name" }, row.title, row.title !== row.name ? h("span", { class: "muted" }, "  " + row.name) : null),
      h("div", { class: "sub" }, row.tools.total ? `${row.tools.enabled} of ${row.tools.total} tools on` : "no tools yet")),
    h("div", { class: "row wrap" }, row.groups.map((group) => h("span", { class: "chip" }, group))),
    h("span", { class: "chip" }, row.origin === "catalog" ? "Catalog" : "Custom"),
    statusOf(row.status));
}

async function connectionPanel(name) {
  const row = await attempt(() => call("GET", "/connections/" + encodeURIComponent(name)));
  if (!row) return;
  const tools = (await attempt(() => call("GET", `/connections/${encodeURIComponent(name)}/tools`)) || { tools: [] }).tools;
  const path = "/connections/" + encodeURIComponent(name);
  const again = async () => { await reload(); connectionPanel(name); };
  const actions = [];
  if (row.status === "needs_configuration") {
    actions.push(h("button", { class: "button primary", onclick: () => { closeLayer(); state.tab = "setup"; render(); } }, "Configure"));
  }
  if (row.auth !== "none" && row.auth !== "bearer" && row.status !== "needs_configuration") {
    actions.push(h("button", { class: "button" + (row.status === "needs_auth" ? " primary" : ""), onclick: () => signInTo(name) },
      row.status === "needs_auth" ? "Sign in" : "Sign in again"));
  }
  actions.push(
    h("button", { class: "button", onclick: async () => {
      const result = await attempt(() => call("POST", path + "/test"));
      if (result) toast(result.ok ? "It answers: " + (result.message || "ok") : "It fails: " + result.message);
      again();
    } }, "Test"),
    h("button", { class: "button", onclick: async () => {
      const result = await attempt(() => call("POST", path + "/refresh"));
      if (result) toast(`${result.total} tools, ${result.created} new`);
      again();
    } }, "Refresh tools"),
    h("span", { class: "spacer" }),
    h("button", { class: "button danger", onclick: async () => {
      if (!confirm(`Remove ${name}? Its tools leave every group.`)) return;
      if (await attempt(() => call("DELETE", path), "Removed")) { closeLayer(); reload(); }
    } }, "Remove"));
  const toggle = (tool) => h("label", { class: "check" },
    h("input", { type: "checkbox", checked: tool.enabled, onchange: async (event) => {
      const body = event.target.checked ? { enable: [tool.name] } : { disable: [tool.name] };
      if (!await attempt(() => call("PATCH", path + "/tools", body))) event.target.checked = !event.target.checked;
      reload();
    } }),
    h("span", { class: "mono" }, tool.name),
    tool.read_only === true ? h("span", { class: "chip" }, "read-only") : null,
    h("span", { class: "muted spacer" }, tool.description.slice(0, 80)));
  open("panel", h("div", { class: "stack" },
    h("div", { class: "row" }, tile(row.icon, row.title), h("h1", {}, row.title), h("span", { class: "spacer" }),
      h("button", { class: "button small", onclick: closeLayer }, "Close")),
    h("div", { class: "row wrap" }, statusOf(row.status), h("span", { class: "chip" }, row.origin === "catalog" ? "Catalog" : "Custom"),
      h("span", { class: "chip" }, row.kind), row.groups.map((group) => h("span", { class: "chip" }, group))),
    row.message ? h("p", { class: "muted" }, row.message) : null,
    h("div", { class: "row wrap" }, actions),
    h("h3", {}, `Tools (${tools.length})`),
    tools.length ? h("div", { class: "tools" }, tools.map(toggle)) : h("p", { class: "muted" }, "No tools yet.")));
}

async function signInTo(name) {
  const started = await attempt(() => call("POST", `/connections/${encodeURIComponent(name)}/connect`));
  if (!started) return;
  if (started.connected) {
    toast("Already signed in");
    return reload();
  }
  const done = async () => { closeLayer(); await reload(); connectionPanel(name); };
  const timer = setInterval(async () => {
    if (!layer.querySelector("[data-waiting]")) return clearInterval(timer);
    const row = await call("GET", "/connections/" + encodeURIComponent(name)).catch(() => null);
    if (row && row.status === "connected") { clearInterval(timer); toast("Signed in"); done(); }
  }, 2500);
  open("dialog", h("div", { class: "stack", "data-waiting": "1" },
    h("h1", {}, "Sign in to " + name),
    h("p", {}, "Open the page, sign in and approve. This closes by itself when the provider sends you back."),
    h("div", { class: "row" },
      h("a", { class: "button primary", href: started.url, target: "_blank", rel: "noopener noreferrer" }, "Open the sign-in page"),
      h("button", { class: "button", onclick: () => copy(started.url, "Link") }, "Copy the link"),
      h("span", { class: "spacer" }), h("button", { class: "button", onclick: done }, "Close"))));
}

async function connectDialog() {
  const catalog = (await attempt(() => call("GET", "/catalog")) || { entries: [] }).entries;
  let mode = "catalog";
  const draw = () => open("dialog", h("div", { class: "stack" },
    h("div", { class: "row" }, h("h1", {}, "Connect"), h("span", { class: "spacer" }),
      h("div", { class: "segmented" },
        h("button", { "aria-pressed": String(mode === "catalog"), onclick: () => { mode = "catalog"; draw(); } }, "Catalog"),
        h("button", { "aria-pressed": String(mode === "custom"), onclick: () => { mode = "custom"; draw(); } }, "Custom"))),
    mode === "catalog" ? catalogPicker(catalog) : customForm()));
  draw();
}

async function added(row) {
  closeLayer();
  await reload();
  if (row.status === "needs_configuration") {
    state.tab = "setup";
    render();
    toast(row.title + " needs configuration");
  } else if (row.status === "needs_auth") {
    signInTo(row.name);
  } else {
    toast(row.title + " connected");
  }
}

function catalogPicker(catalog) {
  const list = h("div", { class: "list" });
  const fill = (text) => {
    const words = text.toLowerCase().split(/\s+/).filter(Boolean);
    const shown = catalog.filter((entry) => {
      const hay = [entry.id, entry.name, entry.category, entry.summary].join(" ").toLowerCase();
      return words.every((word) => hay.includes(word));
    });
    list.replaceChildren(...(shown.length ? shown.map(pick) : [h("div", { class: "empty" }, "Nothing in the catalog matches. Add it as Custom.")]));
  };
  const pick = (entry) => h("button", { class: "item", onclick: async () => {
    const body = { catalog: entry.id };
    if (entry.added.length) {
      const name = prompt(`${entry.name} is already connected as ${entry.added.join(", ")}. Name for this one:`, entry.id + "-2");
      if (!name) return;
      body.name = name;
    }
    const row = await attempt(() => call("POST", "/connections", body));
    if (row) added(row);
  } },
    tile(entry.icon, entry.name),
    h("div", { class: "spacer" }, h("div", { class: "name" }, entry.name), h("div", { class: "sub" }, entry.summary)),
    h("span", { class: "chip" }, entry.category),
    entry.setup.length ? h("span", { class: "chip" }, "needs configuration") : null,
    entry.added.length ? h("span", { class: "chip" }, "connected") : null);
  fill("");
  return h("div", { class: "stack" },
    h("input", { class: "field", type: "search", placeholder: "Search the catalog", autofocus: true, oninput: (event) => fill(event.target.value) }),
    list);
}

function customForm() {
  const kind = h("select", { class: "field" },
    h("option", { value: "mcp" }, "MCP server"), h("option", { value: "openapi" }, "OpenAPI spec"));
  const name = h("input", { class: "field", placeholder: "my-service", required: true, pattern: "[a-z][a-z0-9_-]{0,31}" });
  const url = h("input", { class: "field", type: "url", placeholder: "https://mcp.example.com/mcp", required: true });
  const base = h("input", { class: "field", type: "url", placeholder: "https://api.example.com" });
  const oauth = h("input", { type: "checkbox" });
  const headers = h("textarea", { class: "field mono", rows: "3", placeholder: "Authorization: Bearer your-token" });
  const urlLabel = h("span", {}, "MCP URL");
  const baseRow = h("label", { class: "form", hidden: true }, h("span", {}, "Base URL"), base,
    h("small", {}, "Where the API answers, when the spec does not say."));
  const oauthRow = h("label", { class: "check" }, oauth, "It signs in through a browser (OAuth)");
  kind.addEventListener("change", () => {
    const spec = kind.value === "openapi";
    urlLabel.textContent = spec ? "Spec URL" : "MCP URL";
    url.placeholder = spec ? "https://api.example.com/openapi.json" : "https://mcp.example.com/mcp";
    baseRow.hidden = !spec;
    oauthRow.hidden = spec;
  });
  return h("form", { class: "stack", onsubmit: async (event) => {
    event.preventDefault();
    const body = { name: name.value.trim(), kind: kind.value, headers: {} };
    if (kind.value === "mcp") {
      body.url = url.value.trim();
      if (oauth.checked) body.auth = "oauth";
    } else {
      body.spec_url = url.value.trim();
      if (base.value.trim()) body.base_url = base.value.trim();
    }
    for (const line of headers.value.split("\n")) {
      const at = line.indexOf(":");
      if (at > 0 && line.slice(at + 1).trim()) body.headers[line.slice(0, at).trim()] = line.slice(at + 1).trim();
    }
    const row = await attempt(() => call("POST", "/connections", body));
    if (row) added(row);
  } },
    h("div", { class: "row" }, h("label", { class: "form" }, h("span", {}, "Kind"), kind),
      h("label", { class: "form spacer" }, h("span", {}, "Name"), name)),
    h("label", { class: "form" }, urlLabel, url),
    baseRow, oauthRow,
    h("label", { class: "form" }, h("span", {}, "Headers"), headers,
      h("small", {}, "One per line. Each value is kept as a secret and never shown again.")),
    h("div", { class: "row" }, h("span", { class: "spacer" }), h("button", { class: "button primary" }, "Add")));
}

function setupView() {
  if (!state.setup.length) {
    return h("div", { class: "list" }, h("div", { class: "empty" }, "Nothing needs configuration."));
  }
  return h("div", { class: "stack" }, state.setup.map(setupCard));
}

function setupCard(entry) {
  const inputs = {};
  const fields = entry.fields.map((field) => {
    const input = h("input", {
      class: "field", type: field.secret ? "password" : "text", autocomplete: "off",
      value: field.secret ? "" : (field.value || ""),
      placeholder: field.set ? (field.secret ? "set — type to replace" : "") : (field.required ? "required" : "optional"),
    });
    inputs[field.name] = input;
    return h("label", { class: "form" }, h("span", {}, field.label), input, field.help ? h("small", {}, field.help) : null);
  });
  return h("form", { class: "card stack", onsubmit: async (event) => {
    event.preventDefault();
    const values = {};
    for (const field of entry.fields) {
      const typed = inputs[field.name].value.trim();
      if (typed && (field.secret || typed !== (field.value || ""))) values[field.name] = typed;
    }
    if (!Object.keys(values).length) return toast("Nothing to save");
    const view = await attempt(() => call("PUT", "/setup/" + encodeURIComponent(entry.connection), { values }), "Saved");
    if (!view) return;
    await reload();
    const row = state.connections.find((one) => one.name === entry.connection);
    if (row && row.status === "needs_auth") signInTo(row.name);
  } },
    h("div", { class: "row" }, tile(entry.icon, entry.title), h("h2", {}, entry.title),
      entry.title !== entry.connection ? h("span", { class: "muted" }, entry.connection) : null,
      h("span", { class: "spacer" }),
      h("span", { class: "status" }, h("span", { class: "dot " + (entry.complete ? "connected" : "needs_configuration") }),
        entry.complete ? "Configured" : "Needs configuration")),
    entry.instructions.length ? h("ol", { class: "steps" }, entry.instructions.map((line) => h("li", {}, line))) : null,
    entry.redirect_url ? h("div", { class: "stack" }, h("h3", {}, "Redirect URL to register"), codeBlock(entry.redirect_url, "Redirect URL")) : null,
    fields,
    h("div", { class: "row" },
      entry.docs ? h("a", { href: entry.docs, target: "_blank", rel: "noopener noreferrer" }, "Documentation") : null,
      h("span", { class: "spacer" }), h("button", { class: "button primary" }, "Save")));
}

function groupsView() {
  if (!state.groups.length) {
    return h("div", { class: "list" }, h("div", { class: "empty stack" },
      h("p", {}, "No groups yet. A group is a set of connections with an MCP address and keys of its own."),
      h("div", { class: "row choice" },
        h("button", { class: "button primary", onclick: async () => {
          const group = await attempt(() => call("POST", "/groups", { name: "everything", all: true }), "Group made");
          if (group) { await reload(); groupPanel(group.name); }
        } }, "One group with everything"),
        h("button", { class: "button", onclick: newGroup }, "A group you pick"))));
  }
  return h("div", { class: "list" }, state.groups.map((group) => h("button", { class: "item", onclick: () => groupPanel(group.name) },
    tile({ text: group.name.slice(0, 2).toUpperCase() }, group.name),
    h("div", { class: "spacer" }, h("div", { class: "name" }, group.name),
      h("div", { class: "sub" }, group.description || group.url)),
    h("div", { class: "row wrap" }, group.all ? h("span", { class: "chip all" }, "all")
      : group.connections.map((one) => h("span", { class: "chip" }, `${one.name} · ${one.tools}`))),
    h("span", { class: "chip" }, group.keys === 1 ? "1 key" : `${group.keys} keys`))));
}

function newGroup() {
  const name = h("input", { class: "field", placeholder: "work", required: true, pattern: "[a-z][a-z0-9_-]{0,31}", autofocus: true });
  const description = h("input", { class: "field", placeholder: "What it is for" });
  const everything = h("input", { type: "checkbox" });
  open("dialog", h("form", { class: "stack", onsubmit: async (event) => {
    event.preventDefault();
    const body = { name: name.value.trim(), description: description.value.trim(), all: everything.checked };
    const group = await attempt(() => call("POST", "/groups", body), "Group made");
    if (group) { await reload(); groupPanel(group.name); }
  } },
    h("h1", {}, "New group"),
    h("label", { class: "form" }, h("span", {}, "Name"), name,
      h("small", {}, "Lower case letters, digits and dashes. It is part of the group's MCP address.")),
    h("label", { class: "form" }, h("span", {}, "Description"), description),
    h("label", { class: "check" }, everything, "It holds every connection, now and later"),
    h("div", { class: "row" }, h("span", { class: "spacer" }),
      h("button", { class: "button", type: "button", onclick: closeLayer }, "Cancel"), h("button", { class: "button primary" }, "Create"))));
}

async function groupPanel(name, made) {
  const group = await attempt(() => call("GET", "/groups/" + encodeURIComponent(name)));
  if (!group) return;
  const path = "/groups/" + encodeURIComponent(name);
  const again = async (key) => { await reload(); groupPanel(name, key); };
  const inGroup = Object.fromEntries(group.connections.map((one) => [one.name, one]));
  const connectionRow = (row) => {
    const mine = inGroup[row.name];
    if (group.all) {
      return h("div", { class: "row" }, tile(row.icon, row.title),
        h("div", { class: "spacer" }, h("div", { class: "name" }, row.name),
          h("div", { class: "sub muted" }, mine ? `${mine.tools} tools` : "no tools yet")));
    }
    const select = h("select", { class: "field", onchange: async (event) => {
      const mode = event.target.value;
      if (mode === "none") await attempt(() => call("DELETE", `${path}/connections/${encodeURIComponent(row.name)}`));
      else if (mode === "specific") return pickTools(name, row.name, mine ? mine.tool_names : [], again);
      else await attempt(() => call("PUT", `${path}/connections/${encodeURIComponent(row.name)}`, { tools: mode }));
      again();
    } },
      h("option", { value: "none", selected: !mine }, "Not in this group"),
      h("option", { value: "all", selected: mine && mine.mode === "all" }, "All tools"),
      h("option", { value: "read-only", selected: mine && mine.mode === "read-only" }, "Read-only tools"),
      h("option", { value: "specific", selected: mine && mine.mode === "specific" }, "Chosen tools…"));
    return h("div", { class: "row" }, tile(row.icon, row.title),
      h("div", { class: "spacer" }, h("div", { class: "name" }, row.name),
        h("div", { class: "sub muted" }, mine ? `${mine.tools} of ${row.tools.total} tools` : `${row.tools.total} tools`)),
      mine && mine.mode === "specific"
        ? h("button", { class: "button small", onclick: () => pickTools(name, row.name, mine.tool_names, again) }, "Choose") : null,
      select);
  };
  const keyRow = (key) => h("div", { class: "row" },
    h("div", { class: "spacer" }, h("span", { class: "name" }, key.label || "key"), h("span", { class: "muted mono" }, `  cmd_${key.prefix}…`)),
    h("button", { class: "button small", onclick: async () => {
      if (!confirm(`Rotate ${key.label}? The old key stops working at once.`)) return;
      const fresh = await attempt(() => call("POST", `${path}/keys/${encodeURIComponent(key.id)}/rotate`));
      if (fresh) again(fresh);
    } }, "Rotate"),
    h("button", { class: "button small danger", onclick: async () => {
      if (!confirm(`Revoke ${key.label}? Whatever uses it stops working at once.`)) return;
      await attempt(() => call("DELETE", `${path}/keys/${encodeURIComponent(key.id)}`), "Revoked");
      again();
    } }, "Revoke"));
  const label = h("input", { class: "field", placeholder: "Label, such as the agent that will use it" });
  const config = made ? made.mcp_config : group.mcp_config;
  open("panel", h("div", { class: "stack" },
    h("div", { class: "row" }, h("h1", {}, group.name), group.all ? h("span", { class: "chip all" }, "all") : null,
      h("span", { class: "spacer" }),
      h("button", { class: "button small danger", onclick: async () => {
        if (!confirm(`Delete ${group.name}? Its keys stop working at once.`)) return;
        if (await attempt(() => call("DELETE", path), "Deleted")) { closeLayer(); reload(); }
      } }, "Delete"),
      h("button", { class: "button small", onclick: closeLayer }, "Close")),
    group.description ? h("p", { class: "muted" }, group.description) : null,
    h("h3", {}, "MCP address"), codeBlock(group.url, "Address"),
    made ? h("div", { class: "once stack" },
      h("h2", {}, `Key “${made.label}” — shown only now`), codeBlock(made.key, "Key"),
      h("p", { class: "muted" }, "Copy it now. The snippets below already hold it.")) : null,
    h("h3", {}, "Connections"),
    group.all ? h("p", { class: "muted" }, "This group holds every connection, and takes each new one by itself.") : null,
    state.connections.length ? state.connections.map(connectionRow) : h("p", { class: "muted" }, "Connect something first."),
    h("h3", {}, "Keys"),
    group.keys.length ? group.keys.map(keyRow) : h("p", { class: "muted" }, "No keys yet. An agent needs one to use this group."),
    h("form", { class: "row", onsubmit: async (event) => {
      event.preventDefault();
      const fresh = await attempt(() => call("POST", path + "/keys", { label: label.value.trim() }));
      if (fresh) again(fresh);
    } }, label, h("button", { class: "button primary" }, "Create key")),
    h("h3", {}, "Claude Code"), codeBlock(config.claude_code, "Command"),
    h("h3", {}, "Codex"), codeBlock(config.codex, "Config"),
    h("h3", {}, "Any MCP client"), codeBlock(config.json, "Config")));
}

async function pickTools(group, connection, chosen, again) {
  const tools = (await attempt(() => call("GET", `/connections/${encodeURIComponent(connection)}/tools`)) || { tools: [] }).tools;
  const boxes = tools.map((tool) => [tool.name, h("input", { type: "checkbox", checked: chosen.includes(tool.name) })]);
  open("dialog", h("form", { class: "stack", onsubmit: async (event) => {
    event.preventDefault();
    const names = boxes.filter(([, box]) => box.checked).map(([name]) => name);
    const path = `/groups/${encodeURIComponent(group)}/connections/${encodeURIComponent(connection)}`;
    if (names.length) await attempt(() => call("PUT", path, { tools: names }));
    else await attempt(() => call("DELETE", path));
    again();
  } },
    h("h1", {}, `Tools of ${connection} in ${group}`),
    h("div", { class: "tools" }, tools.map((tool, index) => h("label", { class: "check" }, boxes[index][1],
      h("span", { class: "mono" }, tool.name), tool.read_only === true ? h("span", { class: "chip" }, "read-only") : null))),
    h("div", { class: "row" }, h("span", { class: "spacer" }),
      h("button", { class: "button", type: "button", onclick: () => again() }, "Cancel"), h("button", { class: "button primary" }, "Save"))));
}

async function start() {
  const asked = new URLSearchParams(location.hash.slice(1));
  const code = asked.get("code");
  if (["connections", "setup", "groups"].includes(asked.get("tab"))) state.tab = asked.get("tab");
  if (code) {
    asked.delete("code");
    history.replaceState(null, "", location.pathname + (asked.toString() ? "#" + asked : ""));
    try {
      await call("POST", "/session", { code });
    } catch (err) {
      return signIn(err.message);
    }
  }
  try {
    await load();
  } catch (err) {
    if (err.status === 401) return signIn();
    app.replaceChildren(h("div", { class: "signin card stack" }, h("h1", {}, "Connectors"), h("p", {}, err.message),
      h("button", { class: "button", onclick: start }, "Try again")));
    return;
  }
  render();
  if (asked.get("group")) groupPanel(asked.get("group"));
  else if (asked.get("connection")) connectionPanel(asked.get("connection"));
}

window.addEventListener("focus", () => {
  if (!layer.firstChild && app.querySelector(".page")) reload();
});
start();
