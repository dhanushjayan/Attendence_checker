const FORM_URL =
  "https://docs.google.com/forms/d/e/1FAIpQLSf-P8TxRmDkBCU9Vh7kT5Lel5vyQYOmPayra9huiLhHZXQu1g/viewform";
const STORAGE_KEY = "attendance_pages_profiles_v2";

const DEFAULT_PROFILES = [
  {
    id: "person-1",
    register_number: "252410024",
    name: "Dhanush H",
    company_name: "Adventis Technologies",
    reporting_time: "08:00",
    designation: "AI/ML Intern",
    supervisor_name: "Suganya",
    supervisor_contact: "+ 91 95516 06253",
  },
  {
    id: "person-2",
    register_number: "252410007",
    name: "Vishal R",
    company_name: "Adventis Technologies",
    reporting_time: "08:00",
    designation: "UI/UX Design Intern",
    supervisor_name: "Suganya",
    supervisor_contact: "+ 91 95516 06253",
  },
  {
    id: "person-3",
    register_number: "252410002",
    name: "Abilash",
    company_name: "Black Straw",
    reporting_time: "08:00",
    designation: "QA",
    supervisor_name: "Ashwini priya",
    supervisor_contact: "+ 91 95516 06253",
  },
];

function loadProfiles() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (raw) return JSON.parse(raw);
  } catch {
    // ignore storage errors
  }
  return structuredClone(DEFAULT_PROFILES);
}

function saveProfiles(profiles) {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(profiles));
  } catch {
    // ignore storage errors
  }
}

function formatToday(mode) {
  const now = new Date();
  const dd = String(now.getDate()).padStart(2, "0");
  const mm = String(now.getMonth() + 1).padStart(2, "0");
  const yyyy = String(now.getFullYear());
  if (mode === "YYYY-MM-DD") return `${yyyy}-${mm}-${dd}`;
  if (mode === "DD-MM-YYYY") return `${dd}-${mm}-${yyyy}`;
  return `${dd}/${mm}/${yyyy}`;
}

function buildPrefillUrl(profile, dateVal) {
  const params = new URLSearchParams({
    usp: "pp_url",
    "entry.1229001317": profile.register_number.trim(),
    "entry.1750006130": profile.name.trim(),
    "entry.1658021481": dateVal.trim(),
    "entry.906814969": profile.company_name.trim(),
    "entry.453167029": profile.reporting_time.trim(),
    "entry.1218878544": profile.designation.trim(),
    "entry.528179338": profile.supervisor_name.trim(),
    "entry.1388574936": profile.supervisor_contact.trim(),
  });
  return `${FORM_URL}?${params.toString()}`;
}

function escapeHtml(v) {
  return String(v ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

let profiles = loadProfiles();

function syncDateField() {
  const mode = document.getElementById("date-format").value;
  const input = document.getElementById("date-value");
  if (mode !== "custom") {
    input.value = formatToday(mode);
    input.readOnly = true;
  } else {
    input.readOnly = false;
  }
}

function updateLinks() {
  const dateVal = document.getElementById("date-value").value;
  profiles.forEach((p, idx) => {
    const link = document.getElementById(`open-link-${idx}`);
    if (link) link.href = buildPrefillUrl(p, dateVal);
  });
}

function render() {
  const grid = document.getElementById("cards-grid");
  const dateVal = document.getElementById("date-value").value;
  grid.innerHTML = "";

  profiles.forEach((profile, idx) => {
    const card = document.createElement("article");
    card.className = "card";
    const url = buildPrefillUrl(profile, dateVal);
    card.innerHTML = `
      <div class="card-head">
        <div>
          <span class="slot">STEP ${idx + 1}</span>
          <strong>${escapeHtml(profile.name)}</strong>
        </div>
      </div>
      <div class="two-col">
        <div class="field">
          <label>Register Number</label>
          <input type="text" class="mono" data-field="register_number" value="${escapeHtml(profile.register_number)}" />
        </div>
        <div class="field">
          <label>Name</label>
          <input type="text" data-field="name" value="${escapeHtml(profile.name)}" />
        </div>
      </div>
      <div class="two-col">
        <div class="field">
          <label>Company Name</label>
          <input type="text" data-field="company_name" value="${escapeHtml(profile.company_name)}" />
        </div>
        <div class="field">
          <label>Reporting Time (24h HH:MM)</label>
          <input type="text" class="mono" data-field="reporting_time" value="${escapeHtml(profile.reporting_time)}" />
        </div>
      </div>
      <div class="field">
        <label>Designation</label>
        <input type="text" data-field="designation" value="${escapeHtml(profile.designation)}" />
      </div>
      <div class="two-col">
        <div class="field">
          <label>Supervisor Name</label>
          <input type="text" data-field="supervisor_name" value="${escapeHtml(profile.supervisor_name)}" />
        </div>
        <div class="field">
          <label>Supervisor Contact</label>
          <input type="text" class="mono" data-field="supervisor_contact" value="${escapeHtml(profile.supervisor_contact)}" />
        </div>
      </div>
      <div class="card-actions">
        <a id="open-link-${idx}" class="btn-primary" href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">
          Open Pre-filled Form (${escapeHtml(profile.name)})
        </a>
        <button type="button" class="btn-secondary btn-copy" data-idx="${idx}">Copy Values</button>
      </div>
    `;

    card.querySelectorAll("input").forEach((inp) => {
      inp.addEventListener("input", (ev) => {
        const key = ev.target.dataset.field;
        profiles[idx][key] = ev.target.value;
        saveProfiles(profiles);
        updateLinks();
      });
    });

    card.querySelector(".btn-copy").addEventListener("click", async (ev) => {
      const current = profiles[idx];
      const d = document.getElementById("date-value").value;
      const summary = [
        `Register Number: ${current.register_number}`,
        `Name: ${current.name}`,
        `Date: ${d}`,
        `Company Name: ${current.company_name}`,
        `Reporting Time: ${current.reporting_time}`,
        `Designation: ${current.designation}`,
        `Internship Supervisor Name: ${current.supervisor_name}`,
        `Supervisor Contact No: ${current.supervisor_contact}`,
      ].join("\n");
      await navigator.clipboard.writeText(summary);
      ev.target.textContent = "Copied!";
      setTimeout(() => {
        ev.target.textContent = "Copy Values";
      }, 1400);
    });

    grid.appendChild(card);
  });
}

document.addEventListener("DOMContentLoaded", () => {
  syncDateField();
  render();
  document.getElementById("date-format").addEventListener("change", () => {
    syncDateField();
    updateLinks();
  });
  document.getElementById("date-value").addEventListener("input", updateLinks);
  document.getElementById("reset-btn").addEventListener("click", () => {
    profiles = structuredClone(DEFAULT_PROFILES);
    saveProfiles(profiles);
    syncDateField();
    render();
  });
});
