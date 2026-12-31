(function () {
  const sidebar = document.getElementById("sidebar");
  const backdrop = document.getElementById("sidebarBackdrop");
  const toggle = document.getElementById("sidebarToggle");
  function closeSidebar() { if (sidebar) sidebar.classList.remove("open"); if (backdrop) backdrop.classList.remove("show"); }
  if (toggle) toggle.addEventListener("click", function () {
    sidebar.classList.toggle("open");
    backdrop.classList.toggle("show");
  });
  if (backdrop) backdrop.addEventListener("click", closeSidebar);

  // Journal entry rows: add/remove dynamic lines and show live debit/credit totals.
  const journalTable = document.getElementById("journalLines");
  if (journalTable) {
    const body = journalTable.querySelector("tbody");
    const tpl = document.getElementById("journalLineTemplate");
    function recalc() {
      let debit = 0, credit = 0;
      body.querySelectorAll("tr").forEach(function (row) {
        debit += parseFloat(row.querySelector('[name="debit"]').value || 0);
        credit += parseFloat(row.querySelector('[name="credit"]').value || 0);
      });
      const d = document.getElementById("totalDebit"), c = document.getElementById("totalCredit"), s = document.getElementById("balanceState");
      d.textContent = debit.toFixed(2); c.textContent = credit.toFixed(2);
      const balanced = Math.abs(debit - credit) < 0.005;
      s.textContent = balanced ? "Balanced" : "Out of balance by " + Math.abs(debit - credit).toFixed(2);
      s.className = balanced ? "text-success fw-semibold" : "text-danger fw-semibold";
      const submit = document.getElementById("postJournalButton");
      if (submit) submit.disabled = !balanced || debit === 0;
    }
    document.getElementById("addJournalLine").addEventListener("click", function () {
      body.insertAdjacentHTML("beforeend", tpl.innerHTML.replace(/__prefix__/g, body.children.length));
      recalc();
    });
    journalTable.addEventListener("input", function (e) {
      if (e.target.name === "debit" || e.target.name === "credit") recalc();
    });
    journalTable.addEventListener("click", function (e) {
      if (e.target.closest(".remove-line")) { e.target.closest("tr").remove(); recalc(); }
    });
    recalc();
  }

  // Generic dependent selects: location options filtered by selected warehouse data attributes.
  document.querySelectorAll("[data-location-for]").forEach(function (select) {
    const target = document.getElementById(select.dataset.locationFor);
    if (!target) return;
    function filter() {
      const wh = select.value;
      Array.from(target.options).forEach(function (opt) { if (opt.dataset.warehouse) opt.hidden = opt.dataset.warehouse !== wh; });
      const chosen = target.selectedOptions[0];
      if (chosen && chosen.dataset.warehouse && chosen.dataset.warehouse !== wh) target.value = "";
    }
    select.addEventListener("change", filter); filter();
  });

  // Inline formsets: optionally hide extra rows behind an add button where configured.
  document.querySelectorAll("[data-add-row]").forEach(function (button) {
    button.addEventListener("click", function () {
      const rows = document.getElementById(button.dataset.addRow);
      const template = document.getElementById(button.dataset.template);
      const total = document.getElementById(button.dataset.total);
      const prefix = template.innerHTML.replace(/__prefix__/g, rows.children.length);
      rows.insertAdjacentHTML("beforeend", prefix);
      if (total) total.value = parseInt(total.value || "0", 10) + 1;
    });
  });

  // Confirm destructive or posting actions.
  document.querySelectorAll("form[data-confirm]").forEach(function (form) {
    form.addEventListener("submit", function (e) { if (!window.confirm(form.dataset.confirm)) e.preventDefault(); });
  });
})();
