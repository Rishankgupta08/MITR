/*
 * Auto-fills client/customer details (email, phone, address) as soon as an
 * existing company name is typed or chosen in Add Task or Add Subscription.
 */
(function () {
  'use strict';

  var cachedClients = null;
  var fetchPromise = null;

  function loadClients() {
    if (cachedClients !== null) {
      return Promise.resolve(cachedClients);
    }
    if (fetchPromise) {
      return fetchPromise;
    }
    fetchPromise = fetch('/api/client-lookup/', {
      credentials: 'same-origin',
      headers: { 'Accept': 'application/json' },
    })
      .then(function (resp) {
        if (!resp.ok) return { clients: [] };
        return resp.json();
      })
      .then(function (data) {
        cachedClients = (data && Array.isArray(data.clients)) ? data.clients : [];
        return cachedClients;
      })
      .catch(function () {
        cachedClients = [];
        return cachedClients;
      });
    return fetchPromise;
  }

  function flashBadge(badgeEl, companyName) {
    if (!badgeEl) return;
    badgeEl.textContent = '✓ Auto-filled details for ' + companyName;
    badgeEl.style.display = 'inline-block';
    clearTimeout(badgeEl._hideTimer);
    badgeEl._hideTimer = setTimeout(function () {
      badgeEl.style.display = 'none';
    }, 3500);
  }

  function attachAutofill(cfg) {
    var companyInput = document.querySelector(cfg.companySelector);
    if (!companyInput || companyInput.dataset.mitrAutofillBound === '1') {
      return;
    }
    companyInput.dataset.mitrAutofillBound = '1';
    companyInput.setAttribute('autocomplete', 'off');

    var emailInput = cfg.emailSelector ? document.querySelector(cfg.emailSelector) : null;
    var phoneInput = cfg.phoneSelector ? document.querySelector(cfg.phoneSelector) : null;
    var addressInput = cfg.addressSelector ? document.querySelector(cfg.addressSelector) : null;
    var badgeEl = cfg.badgeSelector ? document.querySelector(cfg.badgeSelector) : null;

    // Build suggestion dropdown right below companyInput
    var parent = companyInput.parentElement;
    if (parent && getComputedStyle(parent).position === 'static') {
      parent.style.position = 'relative';
    }

    var menu = document.createElement('div');
    menu.className = 'mitr-client-suggest-menu';
    menu.style.cssText = [
      'position:absolute',
      'left:0',
      'right:0',
      'top:100%',
      'margin-top:4px',
      'background:#ffffff',
      'border:1px solid #cbd5cf',
      'border-radius:10px',
      'box-shadow:0 12px 28px rgba(0,0,0,0.16)',
      'max-height:210px',
      'overflow-y:auto',
      'z-index:9999',
      'display:none',
    ].join(';');
    parent.appendChild(menu);

    function applyClient(client, setCompanyValue) {
      if (!client) return;
      if (setCompanyValue) {
        companyInput.value = client.name;
      }
      if (emailInput && client.email) {
        emailInput.value = client.email;
      }
      if (phoneInput && client.phone) {
        phoneInput.value = client.phone;
      }
      if (addressInput && client.address) {
        addressInput.value = client.address;
      }
      flashBadge(badgeEl, client.name);
    }

    function hideMenu() {
      menu.style.display = 'none';
      menu.innerHTML = '';
    }

    function renderSuggestions(query) {
      loadClients().then(function (clients) {
        var q = (query || '').trim().toLowerCase();
        if (!q) {
          hideMenu();
          return;
        }

        // Exact case-insensitive match -> immediately fill details as user types!
        var exact = null;
        for (var i = 0; i < clients.length; i++) {
          if (clients[i].name.toLowerCase() === q) {
            exact = clients[i];
            break;
          }
        }
        if (exact) {
          applyClient(exact, false);
        }

        var prefix = [];
        var partial = [];
        clients.forEach(function (c) {
          var lower = c.name.toLowerCase();
          if (lower.indexOf(q) === 0) {
            prefix.push(c);
          } else if (lower.indexOf(q) > 0) {
            partial.push(c);
          }
        });
        var matches = prefix.concat(partial).slice(0, 8);
        if (!matches.length || (matches.length === 1 && exact)) {
          hideMenu();
          return;
        }

        menu.innerHTML = '';
        matches.forEach(function (c) {
          var item = document.createElement('button');
          item.type = 'button';
          item.style.cssText = [
            'display:block',
            'width:100%',
            'text-align:left',
            'padding:9px 12px',
            'background:transparent',
            'border:none',
            'border-bottom:1px solid #eef2ef',
            'cursor:pointer',
            'font-family:inherit',
          ].join(';');

          var title = document.createElement('div');
          title.style.cssText = 'font-size:13.5px;font-weight:600;color:#18241e;';
          title.textContent = c.name;

          var sub = document.createElement('div');
          sub.style.cssText = 'font-size:11.5px;color:#5b6e63;margin-top:2px;';
          var meta = [];
          if (c.email) meta.push(c.email);
          if (c.phone) meta.push(c.phone);
          if (c.address) meta.push(c.address.slice(0, 35));
          sub.textContent = meta.join(' · ') || 'Saved company';

          item.appendChild(title);
          item.appendChild(sub);

          item.addEventListener('mouseenter', function () {
            item.style.background = '#f0f6f2';
          });
          item.addEventListener('mouseleave', function () {
            item.style.background = 'transparent';
          });
          item.addEventListener('mousedown', function (e) {
            e.preventDefault();
            applyClient(c, true);
            hideMenu();
          });

          menu.appendChild(item);
        });
        menu.style.display = 'block';
      });
    }

    companyInput.addEventListener('focus', function () {
      loadClients();
      if (companyInput.value.trim()) {
        renderSuggestions(companyInput.value);
      }
    });

    companyInput.addEventListener('input', function () {
      renderSuggestions(companyInput.value);
    });

    companyInput.addEventListener('blur', function () {
      setTimeout(hideMenu, 150);
    });
  }

  document.addEventListener('DOMContentLoaded', function () {
    // 1. Dashboard -> Add New Task form
    attachAutofill({
      companySelector: '#taskForm #client_company',
      emailSelector: '#taskForm #email',
      phoneSelector: '#taskForm #client_phone_number',
      addressSelector: '#taskForm #client_address',
      badgeSelector: '#taskAutofillBadge',
    });

    // 2. Subscriptions -> Add Subscription form
    attachAutofill({
      companySelector: '#subscriptionForm input[name="customer_name"]',
      emailSelector: '#subscriptionForm input[name="customer_email"]',
      phoneSelector: '#subscriptionForm input[name="customer_phone"]',
      badgeSelector: '#subAutofillBadge',
    });
  });
})();
