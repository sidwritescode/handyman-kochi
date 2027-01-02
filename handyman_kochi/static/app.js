(() => {
  'use strict';

  const CATEGORIES = {
    plumbing: ['🔧', 'Plumbing'],
    electrical: ['⚡', 'Electrical'],
    carpentry: ['🪚', 'Carpentry'],
    painting: ['🎨', 'Painting'],
    cleaning: ['🧹', 'Cleaning'],
    appliance: ['🛠️', 'Appliance repair'],
    garden: ['🌿', 'Garden & outdoors'],
    moving: ['📦', 'Moving & lifting'],
    other: ['✨', 'Anything else'],
  };
  const MB = 1024 * 1024;
  // Defaults; the server sends its real limits with /api/about.
  const limits = { image_mb: 5, audio_mb: 5, attachments: 6, counter_cap: 100 };
  // Photos are made smaller before upload, on purpose and with some loss of
  // detail: it saves the poster's data and the board's storage.
  const MAX_IMAGE_SIDE = 1280;
  const IMAGE_QUALITY = 0.72;
  const VOICE_BITS_PER_SECOND = 24000; // plenty for speech
  const MAX_RECORD_SECONDS = 120;

  const $ = (selector, root = document) => root.querySelector(selector);
  const board = $('#board');
  const postDialog = $('#post-dialog');
  const form = $('#post-form');
  const lightbox = $('#lightbox');
  const jobDialog = $('#job-dialog');
  const VOTES_KEY = 'handyman-kochi:votes';
  const NAME_KEY = 'handyman-kochi:name'; // where an older version of the page kept the name
  const ME_KEY = 'handyman-kochi:me';
  // Ways to order the board. "top" is the board's own order: recent, lifted by engagement.
  const SORTS = { top: 'Top', recent: 'Recent', budget: 'Budget', area: 'Area', category: 'Type' };
  const JSON_POST = { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' };

  const state = { jobs: [], loaded: false, category: 'all', query: '', sort: 'top', attachments: [], busy: false,
    people: { people: [], you: null, total: 0, loaded: false } };
  const JOB_LINK = /^#job-(\d{13}-[0-9a-f]{8})$/;   // a link to one job: the page's address, then this
  const cards = new Map();
  const viewed = new Set();          // jobs this page has already counted a click for
  const votes = loadStored(VOTES_KEY); // job id -> 'like' | 'dislike', remembered by this browser
  const me = loadMe();
  // Whether this browser is signed in, as the server tells it (/api/me). Signing
  // in is optional: `offered` is false on a board that has not set it up.
  // `required`: this board asks for a sign-in before posting, commenting, liking and showing a poster's number.
  const account = { known: false, offered: false, required: false, signedIn: false, name: '', phone: '', contact: '' };
  const accountDialog = $('#account-dialog');

  // ---------- small helpers ----------

  function el(tag, props, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props || {})) {
      if (value === null || value === undefined || value === false) continue;
      if (key === 'class') node.className = value;
      else if (key === 'text') node.textContent = value;
      else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
      else node.setAttribute(key, value === true ? '' : value);
    }
    for (const child of children) {
      if (child !== null && child !== undefined && child !== false) node.append(child);
    }
    return node;
  }

  /** Put these children in place of what the node holds, leaving out the
   *  empty ones. replaceChildren() alone would print a null as the word. */
  function fill(node, ...children) {
    node.replaceChildren(...children.filter((child) => child !== null && child !== undefined && child !== false));
  }

  function loadStored(key) {
    try {
      const parsed = JSON.parse(localStorage.getItem(key) || '{}');
      return parsed && typeof parsed === 'object' ? parsed : {};
    } catch (err) {
      return {};
    }
  }

  function saveStored(key, value) {
    try {
      localStorage.setItem(key, JSON.stringify(value));
    } catch (err) { /* private browsing: it just is not remembered */ }
  }

  /**
   * Who this browser is, signed in or not: the browser makes up a private key
   * once and keeps it. The board uses it to let you remove your own posts and
   * to put one name on everything you write. Clear the browser's data and you
   * are a stranger again.
   */
  function loadMe() {
    const stored = loadStored(ME_KEY);
    if (typeof stored.key !== 'string' || !/^[0-9a-f]{32}$/.test(stored.key)) {
      const bytes = new Uint8Array(16);
      window.crypto.getRandomValues(bytes);
      stored.key = Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
    }
    if (typeof stored.name !== 'string') stored.name = loadStored(NAME_KEY).name || '';
    // A contact is ten digits now. One remembered from before may be a number
    // written the long way, which is kept as its ten digits, or an email
    // address, which the form would only refuse: that is forgotten.
    stored.contact = tenDigits(typeof stored.contact === 'string' ? stored.contact : '');
    saveStored(ME_KEY, stored);
    return stored;
  }

  /** Keep the name the board used for us, typed or given, and show it in both forms. */
  function rememberName(name) {
    if (!name || name === me.name) return;
    me.name = name;
    saveStored(ME_KEY, me);
    form.elements.contact_name.value = name;
    $('#comment-form').elements.name.value = name;
  }

  /** Keep a number for the next post, and show it in the form unless another is being typed there. */
  function rememberContact(number) {
    const field = form.elements.contact;
    if (!field.value || field.value === me.contact) field.value = number;
    if (number === me.contact) return;
    me.contact = number;
    saveStored(ME_KEY, me);
  }

  async function api(path, options) {
    const request = Object.assign({}, options);
    request.headers = Object.assign({ 'X-Visitor': me.key }, request.headers);
    let response;
    try {
      response = await fetch(path, request);
    } catch (err) {
      throw new Error('Could not reach Handyman Kochi. Check your connection and try again.');
    }
    let data = null;
    try {
      data = await response.json();
    } catch (err) { /* handled below */ }
    if (!response.ok) {
      // Told to sign in while the page thought it was signed in: the sign-in
      // has lapsed (it does after an hour without use) or was ended from
      // WhatsApp. Ask the board who this is now, so the page shows it.
      if (response.status === 401 && account.signedIn) loadAccount();
      throw new Error((data && data.error) || `Something went wrong (${response.status}).`);
    }
    return data;
  }

  // ---------- signing in ----------
  //
  // No password and nothing to receive: the page shows a code, the visitor
  // sends it from their own WhatsApp to the board's number, and WhatsApp tells
  // the board who they are. This page then asks the board now and then whether
  // the message has arrived. Nothing here decides anything: the server does.

  let signIn = null;       // the code being waited on: { code, number, text, until }
  let signInTimer = 0;

  function showAccount() {
    const button = $('#account');
    button.hidden = !account.offered && !account.signedIn;
    button.classList.toggle('signed-in', account.signedIn);
    button.textContent = account.signedIn ? `✓ ${account.name || account.phone || 'Signed in'}` : 'Sign in';
    button.setAttribute('aria-label', account.signedIn ? 'Your account' : 'Sign in with WhatsApp');
    showWhoWrites();
  }

  /**
   * Someone signed in posts and comments as their account: under its name
   * and, where WhatsApp gave the board one, its number. The board decides
   * that, whatever is sent; the forms show it and stop offering to change
   * here what is not changed here.
   */
  let contactHint = null;
  function showWhoWrites() {
    const hint = $('#contact-hint');
    if (contactHint === null) contactHint = hint.textContent;
    const named = account.signedIn;
    const numbered = account.signedIn && Boolean(account.contact);
    for (const field of [form.elements.contact_name, $('#comment-form').elements.name]) {
      field.readOnly = named;
      field.classList.toggle('locked', named);
      field.title = named ? 'The name on your account. Change it under your account, at the top of the page.' : '';
      if (named) field.value = account.name;
    }
    $('#name-note').textContent = named ? 'from your account' : 'optional';
    const contact = form.elements.contact;
    contact.readOnly = numbered;
    contact.classList.toggle('locked', numbered);
    if (numbered) contact.value = account.contact;
    hint.textContent = numbered
      ? 'Your WhatsApp number, the one you signed in with. Every post of yours carries it, so a number on a card is one its poster really has. Shown on your card.'
      : named
        ? 'Needed, so someone can get in touch about the job: a phone number, its 10 digits only, without +91 or spaces. WhatsApp gave the board no Indian number for your account, so type the one to show on your card.'
        : contactHint;
  }

  /** Ask the board who this browser is. Returns whether it just became signed in. */
  async function loadAccount() {
    let data;
    try {
      data = await api('/api/me');
    } catch (err) {
      return false;   // a board without accounts, or no connection: stay as we are
    }
    const before = account.signedIn;
    const first = !account.known;
    account.known = true;
    account.offered = Boolean(data.sign_in);
    account.required = Boolean(data.sign_in_required);
    $('#step-sign-in').textContent = account.required
      ? 'Sign in once with WhatsApp first: no password, no OTP.' : 'No sign-up, no OTP.';
    account.signedIn = Boolean(data.signed_in);
    account.name = data.name || '';
    account.phone = data.phone || '';
    account.contact = tenDigits(data.contact || '');
    showAccount();
    if (!account.signedIn && me.account) forgetAccountHere();
    if (account.signedIn) {
      if (!me.account) {
        // So that signing out, here or with SIGN OUT on WhatsApp, can take
        // the account's name and number off this device again.
        me.account = true;
        saveStored(ME_KEY, me);
      }
      // Their own number goes into the post form when they sign in, and
      // whenever none is remembered. A different one typed on a post after
      // that is remembered in its place, as it always was: the last thing
      // they did decides. An account with no number to give changes nothing.
      if (account.contact && (!me.contact || (!before && !first))) rememberContact(account.contact);
      // Signing in just now: the account's name is the one to use from here on.
      if (!before && !first) me.name = '';
      if (!me.name && account.name) rememberName(account.name);
    }
    if (before !== account.signedIn && !first) {
      // Which jobs are "mine" has changed, and perhaps which numbers may be
      // seen: the cards are built once and kept, so build them again.
      cards.clear();
      loadJobs(true);
    }
    return account.signedIn && !before;
  }

  /**
   * This browser was signed in and no longer is: the name and number its
   * account put on this device go with the sign-in, so the next person to
   * use the device does not find them filled in. The browser's own key
   * stays: it is what still lets it manage what it posted.
   */
  function forgetAccountHere() {
    delete me.account;
    me.name = '';
    me.contact = '';
    saveStored(ME_KEY, me);
    form.elements.contact_name.value = '';
    form.elements.contact.value = '';
    $('#comment-form').elements.name.value = '';
  }

  function stopWaiting() {
    clearInterval(signInTimer);
    signInTimer = 0;
    signIn = null;
  }

  function prettyNumber(digits) {
    return digits.length === 12 && digits.startsWith('91')
      ? `+91 ${digits.slice(2, 7)} ${digits.slice(7)}` : `+${digits}`;
  }

  function renderAccount(problem) {
    const body = $('#account-body');
    $('#account-title').textContent = account.signedIn ? 'Your account' : 'Sign in with WhatsApp';
    if (account.signedIn) {
      fill(body,
        el('form', { class: 'account-name', novalidate: true, onsubmit: saveName },
          el('label', { class: 'field' },
            el('span', { class: 'label', text: 'Your name' }),
            el('input', { id: 'account-name', type: 'text', maxlength: '80', value: account.name, autocomplete: 'name',
              placeholder: 'Leave empty and we\'ll give you one' }),
            el('span', { class: 'hint', text: 'Shown on your posts and comments and in the list of people. Change it any time; what you already posted keeps the name it has.' })),
          el('button', { class: 'btn btn-accent', type: 'submit', text: 'Save name' })),
        problem ? el('p', { class: 'form-error', role: 'alert', text: problem }) : null,
        el('p', { class: 'hint', text: account.phone
          ? `Signed in with the WhatsApp number ${account.phone}. Your posts and “My jobs” follow you to any phone or computer where you sign in.`
          : 'Signed in with WhatsApp. Your posts and “My jobs” follow you to any phone or computer where you sign in.' }),
        el('div', { class: 'sign-in-go' },
          el('button', { class: 'btn btn-soft', type: 'button', text: 'Sign out of this browser', onclick: signOut })),
        el('p', { class: 'hint', text: 'You are signed out automatically after an hour without using the board. To sign out everywhere at once, send SIGN OUT to the board on WhatsApp.' }),
        el('div', { class: 'sign-in-go' },
          el('button', { class: 'btn btn-soft btn-erase', type: 'button', text: 'Erase my account and my posts', onclick: eraseMe })),
        el('p', { class: 'hint' }, 'This removes your number, your name, the sign-in on every browser and every job you posted. It cannot be undone. ',
          el('a', { href: '/privacy', text: 'What the board keeps' }), '.'));
      return;
    }
    if (problem || !signIn) {
      fill(body,
        signInReason ? el('p', { class: 'sign-in-why', text: signInReason }) : null,
        el('p', { class: problem ? 'form-error' : 'hint', role: problem ? 'alert' : null, text: problem || 'Getting your code…' }),
        problem ? el('div', { class: 'sign-in-go' },
          el('button', { class: 'btn btn-accent', type: 'button', text: 'Get a new code', onclick: startSignIn })) : null);
      return;
    }
    const link = `https://wa.me/${signIn.number}?text=${encodeURIComponent(signIn.text)}`;
    fill(body,
      signInReason ? el('p', { class: 'sign-in-why', text: signInReason }) : null,
      el('p', { class: 'hint', text: 'One WhatsApp message and this browser knows it is you. No password, nothing to remember. '
        + (account.required
          ? 'Reading the board is free; posting, commenting, liking and seeing phone numbers need a sign-in.'
          : 'Signing in is optional: it keeps your posts and “My jobs” with you on every phone and computer.') }),
      el('div', { class: 'sign-in-code', 'aria-label': `Your code is ${signIn.code.split('').join(' ')}`, text: signIn.code }),
      el('ol', { class: 'sign-in-steps' },
        el('li', {}, el('strong', { text: 'Open WhatsApp' }), ' with the button below. The message is already written.'),
        el('li', {}, el('strong', { text: 'Press send.' }), ' Come back here and you are signed in.')),
      el('div', { class: 'sign-in-go' },
        el('a', { class: 'btn btn-wa btn-lg', href: link, target: '_blank', rel: 'noopener noreferrer', text: 'Open WhatsApp' })),
      el('p', { class: 'sign-in-wait', id: 'sign-in-wait', text: 'Waiting for your message…' }),
      el('p', { class: 'hint', text: `On another device? Send ${signIn.code} to ${prettyNumber(signIn.number)} on WhatsApp. The code works once, for ${Math.round(signIn.expires / 60)} minutes.` }));
  }

  async function checkSignIn() {
    if (!signIn || document.visibilityState !== 'visible') return;
    if (Date.now() > signIn.until) {
      stopWaiting();
      renderAccount('That code has run out.');
      return;
    }
    if (await loadAccount()) {
      stopWaiting();
      if (accountDialog.open) accountDialog.close();
      toast(`You are signed in${account.name ? `, ${account.name}` : ''}.`);
    }
  }

  /** Stop asking whether the message has arrived, and keep the code: it is
   *  good for ten minutes, and the board gives one address only so many an hour. */
  function pauseWaiting() {
    clearInterval(signInTimer);
    signInTimer = 0;
  }

  async function startSignIn() {
    pauseWaiting();
    if (signIn && Date.now() < signIn.until - 30000) {
      // The code asked for a moment ago still has time left: show that one again.
      renderAccount('');
      signInTimer = setInterval(checkSignIn, 2500);
      return;
    }
    stopWaiting();
    renderAccount('');
    try {
      const data = await api('/api/login', JSON_POST);
      signIn = { code: data.code, number: data.number, text: data.text, expires: data.expires,
        until: Date.now() + data.expires * 1000 };
    } catch (err) {
      renderAccount(err.message);
      return;
    }
    renderAccount('');
    signInTimer = setInterval(checkSignIn, 2500);
  }

  async function saveName(event) {
    event.preventDefault();
    let data;
    try {
      data = await api('/api/me', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: $('#account-name').value }) });
    } catch (err) {
      renderAccount(err.message);
      return;
    }
    account.name = data.name || '';
    me.name = '';              // so the new name replaces the remembered one in both forms
    rememberName(account.name);
    showAccount();
    renderAccount('');
    toast(`You are now ${account.name}.`);
    if (state.category === 'people') loadPeople();
  }

  async function eraseMe() {
    if (!window.confirm('Erase your account, your number and name, and every job you posted? This cannot be undone.')) return;
    let data;
    try {
      data = await api('/api/me', { method: 'DELETE' });
    } catch (err) {
      renderAccount(err.message);
      return;
    }
    me.name = '';
    me.contact = '';
    saveStored(ME_KEY, me);
    form.elements.contact_name.value = '';
    form.elements.contact.value = '';
    $('#comment-form').elements.name.value = '';
    await loadAccount();
    await loadJobs(true);
    if (accountDialog.open) accountDialog.close();
    toast(`Erased: your account and ${data.jobs} ${data.jobs === 1 ? 'job' : 'jobs'}.`);
  }

  async function signOut() {
    try {
      await api('/api/logout', JSON_POST);
    } catch (err) {
      toast(err.message);
      return;
    }
    await loadAccount();
    accountDialog.close();
    toast('You are signed out of this browser.');
  }

  function openAccount() {
    renderAccount('');
    accountDialog.showModal();
    if (!account.signedIn) startSignIn();
  }

  let signInReason = '';   // why the sign-in sheet was opened, when the board asked for it

  /**
   * Some boards ask for a sign-in before posting, commenting, liking and
   * showing a poster's number. Where this one does and the visitor has not
   * signed in, say what it is for, offer it, and return false. The server
   * checks all the same: this only saves a wasted try.
   */
  function signedInFor(what) {
    if (!account.required || account.signedIn) return true;
    signInReason = `Sign in to ${what}.`;
    openAccount();
    return false;
  }

  let toastTimer = 0;
  function toast(message) {
    const node = $('#toast');
    node.textContent = message;
    node.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { node.hidden = true; }, 4000);
  }

  function timeAgo(seconds) {
    const diff = Math.max(0, Date.now() / 1000 - seconds);
    if (diff < 60) return 'just now';
    if (diff < 3600) return `${Math.floor(diff / 60)} min ago`;
    if (diff < 86400) return `${Math.floor(diff / 3600)} h ago`;
    if (diff < 7 * 86400) {
      const days = Math.floor(diff / 86400);
      return days === 1 ? 'yesterday' : `${days} days ago`;
    }
    return new Date(seconds * 1000).toLocaleDateString('en-IN', { day: 'numeric', month: 'short', year: 'numeric' });
  }

  function rupees(amount) {
    return '₹' + Number(amount).toLocaleString('en-IN');
  }

  /** Work out how a free-text contact can be acted on. */
  function contactLinks(contact) {
    const links = {};
    const email = contact.match(/[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+/);
    if (email) links.mail = 'mailto:' + email[0];
    const digits = contact.replace(/\D/g, '');
    if (!email && digits.length >= 10 && digits.length <= 13) {
      let national = digits;
      if (national.length === 12 && national.startsWith('91')) national = national.slice(2);
      if (national.length === 11 && national.startsWith('0')) national = national.slice(1);
      links.tel = 'tel:' + (national.length === 10 ? '+91' + national : '+' + digits);
      if (national.length === 10 && /^[6-9]/.test(national)) links.whatsapp = 'https://wa.me/91' + national;
    }
    return links;
  }

  /**
   * The ten digits of a phone number however it is written: with spaces,
   * dashes, dots or brackets, and with +91, 91 or 0 in front. '' for anything
   * that is not clearly one phone number, an email address included.
   */
  function tenDigits(value) {
    const text = String(value).trim();
    if (!/^\+?[0-9 ().-]+$/.test(text)) return '';
    let digits = text.replace(/\D/g, '');
    if (text.startsWith('+')) {
      // A "+" announces a country code: it must be India's, and it is not one of the ten.
      if (!digits.startsWith('91')) return '';
      digits = digits.slice(2);
    } else if (digits.length === 12 && digits.startsWith('91')) digits = digits.slice(2);
    else if (digits.length === 11 && digits.startsWith('0')) digits = digits.slice(1);
    return digits.length === 10 ? digits : '';
  }

  const TEN_DIGITS = /^[0-9]{10}$/;   // what the server takes as a contact, and nothing else

  /** Why a contact in the form will not do, or '' if it will. The server checks again. */
  function contactProblem(value) {
    const text = value.trim();
    if (!text) return 'Please say how to reach you: a 10-digit phone number.';
    if (TEN_DIGITS.test(text)) return '';
    if (/^[0-9]+$/.test(text)) return `A phone number has 10 digits. This one has ${text.length}.`;
    return 'Please give a 10-digit phone number, digits only: no spaces, no +91 or 0 in front, and no email address.';
  }

  /** Keep the contact field to digits, ten at most, whatever is typed or dropped into it. */
  function tidyContact(event) {
    const field = event.target;
    const digits = field.value.replace(/\D/g, '').slice(0, 10);
    if (field.value !== digits) field.value = digits;
  }

  /**
   * A number is often pasted the way it is written elsewhere: "+91 98470 12345".
   * The field holds ten characters, so the browser would cut that short before
   * anything could tidy it. Take the paste ourselves: a whole number replaces
   * what is there with its ten digits; anything else goes in where the cursor
   * is, as the digits it has.
   */
  function onContactPaste(event) {
    const pasted = event.clipboardData ? event.clipboardData.getData('text') : '';
    if (!pasted) return;   // nothing readable: the browser pastes as it does, and tidyContact follows
    event.preventDefault();
    const field = event.target;
    const digits = pasted.replace(/\D/g, '');
    const whole = tenDigits(pasted) || tenDigits(digits);
    if (whole) {
      field.value = whole;
      return;
    }
    // A number from another country ("+44 ...") has no ten digits to take:
    // cutting it to ten would leave a number that looks right and is not.
    if (/^\s*\+/.test(pasted)) return;
    const from = typeof field.selectionStart === 'number' ? field.selectionStart : field.value.length;
    const to = typeof field.selectionEnd === 'number' ? field.selectionEnd : field.value.length;
    field.value = (field.value.slice(0, from) + digits + field.value.slice(to)).replace(/\D/g, '').slice(0, 10);
  }

  // ---------- sharing ----------

  function jobLink(id) {
    return location.origin + location.pathname + '#job-' + id;
  }

  /** Hand a link to the job to the phone's share sheet, or else copy it. */
  async function shareJob(job) {
    const url = jobLink(job.id);
    if (navigator.share) {
      try {
        await navigator.share({ title: job.title, text: job.title + ' · Handyman Kochi', url });
        return;
      } catch (err) {
        if (err && err.name === 'AbortError') return;   // they closed the sheet
      }
    }
    let copied = false;
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(url);
        copied = true;
      }
    } catch (err) { /* fall through to the older way */ }
    if (!copied) {
      // Over plain HTTP the clipboard API is not there; a selected field still copies.
      const field = el('textarea', { class: 'visually-hidden', readonly: '' });
      field.value = url;
      (document.querySelector('dialog[open]') || document.body).append(field);
      field.select();
      try { copied = document.execCommand('copy'); } catch (err) { copied = false; }
      field.remove();
    }
    if (copied) toast('Link copied. Paste it anywhere to share this job.');
    else window.prompt('Copy this link to share the job:', url);
  }

  /** Open the job the page's address points at, if it points at one. */
  function openLinkedJob() {
    const match = JOB_LINK.exec(location.hash);
    if (!match || !state.loaded || openJobId === match[1]) return;
    if (state.jobs.some((job) => job.id === match[1])) openJob(match[1]);
    else {
      history.replaceState(null, '', location.pathname + location.search);
      toast('That job is no longer on the board.');
    }
  }

  // ---------- cards ----------

  function categoryOf(job) {
    return CATEGORIES[job.category] ? job.category : 'other';
  }

  function pillAndTime(job) {
    const [icon, label] = CATEGORIES[categoryOf(job)];
    const pills = el('div', { class: 'pills' }, el('span', { class: 'pill', text: `${icon} ${label}` }));
    if (job.resolved) pills.append(el('span', { class: 'pill done', text: '✓ Resolved' }));
    return el('div', { class: 'card-top' },
      pills,
      el('time', { class: 'when', datetime: new Date(job.created * 1000).toISOString(), 'data-created': job.created, text: timeAgo(job.created) }));
  }

  function photoButton(job, images, index, extra) {
    return el('button', {
      class: 'shot', type: 'button', 'aria-label': `Open photo ${index + 1} of ${images.length}`,
      onclick: () => { markViewed(job.id); openLightbox(images, index); },
    },
    el('img', { src: '/media/' + images[index].file, alt: `Photo for “${job.title}”`, loading: 'lazy', decoding: 'async' }),
    extra > 0 && el('span', { class: 'more', text: `+${extra}` }));
  }

  function voiceNotes(job) {
    const clips = job.media.filter((m) => m.kind === 'audio');
    if (!clips.length) return null;
    const voice = el('div', { class: 'voice' });
    for (const clip of clips) {
      voice.append(el('div', { class: 'voice-item' },
        el('span', { 'aria-hidden': 'true', text: '🎙️' }),
        el('audio', {
          controls: true, preload: 'none', src: '/media/' + clip.file,
          'aria-label': `Voice note for “${job.title}”`, onplay: () => markViewed(job.id),
        })));
    }
    return voice;
  }

  /** Budget, who posted, and the buttons to reach them. */
  function contactFoot(job) {
    const foot = el('div', { class: 'card-foot' });
    const budget = job.budget
      ? el('div', { class: 'budget' }, el('small', { text: 'Budget' }), rupees(job.budget))
      : el('div', { class: 'budget open', text: 'Budget open' });
    const who = el('div', { class: 'who' });
    if (job.contact_name) who.append(el('strong', { text: job.contact_name }));
    if (job.contact) who.append(el('div', { text: job.contact }));
    // A board that asks for a sign-in keeps the number back until then.
    if (job.contact_hidden) who.append(el('div', { text: 'Number shown once you sign in' }));
    if (!job.contact_name && !job.contact && !job.contact_hidden) who.textContent = 'No contact left';
    foot.append(el('div', { class: 'budget-row' }, budget, who));

    const actions = el('div', { class: 'actions' });
    if (job.contact_hidden) {
      actions.append(el('button', { class: 'btn btn-number', type: 'button', text: '🔒 Sign in to see the number',
        onclick: () => signedInFor('see the number') }));
    }
    const links = job.contact ? contactLinks(job.contact) : {};
    if (links.tel) actions.append(el('a', { class: 'btn btn-call', href: links.tel, text: '📞 Call' }));
    if (links.whatsapp) actions.append(el('a', { class: 'btn btn-wa', href: links.whatsapp, target: '_blank', rel: 'noopener noreferrer', text: 'WhatsApp' }));
    if (links.mail) actions.append(el('a', { class: 'btn btn-call', href: links.mail, text: '✉️ Email' }));
    if (actions.childElementCount) foot.append(actions);
    // What only the poster can do sits on its own row, under the ways to reach them.
    if (job.mine) {
      foot.append(el('div', { class: 'actions owner' },
        el('button', {
          class: 'btn btn-resolve', type: 'button', text: job.resolved ? 'Reopen' : '✓ Mark resolved',
          onclick: () => setResolved(job.id, !job.resolved),
        }),
        el('button', { class: 'btn btn-remove', type: 'button', text: 'Remove', onclick: () => removeJob(job) })));
    }
    return foot;
  }

  /** Likes and dislikes stop counting at the cap and show as "100+". */
  function showCount(field, value) {
    const number = Number(value) || 0;
    const capped = field === 'likes' || field === 'dislikes';
    return capped && number > limits.counter_cap ? `${limits.counter_cap}+` : String(number);
  }

  /** Like, dislike, comments and how often the job was opened. */
  function reactionBar(job) {
    const count = (field) => el('span', { 'data-count': field, text: showCount(field, job[field]) });
    const vote = (kind, icon, label, field) => el('button', {
      class: 'react ' + kind, type: 'button', 'data-react': kind, 'aria-label': label,
      'aria-pressed': String(votes[job.id] === kind), onclick: () => sendVote(job.id, kind),
    }, icon + ' ', count(field));
    return el('div', { class: 'engage' },
      vote('like', '👍', 'Like', 'likes'),
      vote('dislike', '👎', 'Dislike', 'dislikes'),
      el('button', { class: 'react talk', type: 'button', 'aria-label': 'Comments', onclick: () => openJob(job.id, true) },
        '💬 ', count('comment_count')),
      el('button', { class: 'react share', type: 'button', 'aria-label': 'Share this job', onclick: () => shareJob(job) }, '↗ Share'),
      el('span', { class: 'views', title: 'Times opened' }, '👁 ', count('views')));
  }

  /** Bring the counts and vote buttons under `root` up to date with `job`. */
  function updateCounts(root, job) {
    root.querySelectorAll('[data-count]').forEach((node) => {
      const field = node.getAttribute('data-count');
      node.textContent = showCount(field, job[field]);
    });
    root.querySelectorAll('[data-react]').forEach((node) => {
      node.setAttribute('aria-pressed', String(votes[job.id] === node.getAttribute('data-react')));
    });
  }

  /** Take the server's latest version of one job into the list and the page. */
  function applyJob(fresh) {
    const job = Object.assign({}, fresh);
    delete job.comments;
    const index = state.jobs.findIndex((other) => other.id === job.id);
    if (index >= 0) state.jobs[index] = job;
    document.querySelectorAll(`[data-job="${job.id}"]`).forEach((root) => updateCounts(root, job));
  }

  function buildCard(job) {
    const images = job.media.filter((m) => m.kind === 'image');
    const card = el('article', { class: 'card', 'data-cat': categoryOf(job), 'data-job': job.id });
    if (job.resolved) card.setAttribute('data-resolved', '');

    if (images.length) {
      const shown = images.slice(0, 4);
      const gallery = el('div', { class: 'gallery ' + ['one', 'two', 'three', 'four'][shown.length - 1] });
      shown.forEach((image, index) => {
        gallery.append(photoButton(job, images, index, index === shown.length - 1 ? images.length - shown.length : 0));
      });
      card.append(gallery);
    }

    const body = el('div', { class: 'card-body' },
      pillAndTime(job),
      el('h3', {}, el('button', { class: 'title-btn', type: 'button', text: job.title, onclick: () => openJob(job.id) })));
    if (job.description) body.append(el('p', { class: 'desc clamped', text: job.description }));
    const voice = voiceNotes(job);
    if (voice) body.append(voice);
    if (job.area) body.append(el('span', { class: 'place', text: '📍 ' + job.area }));
    card.append(body);

    const foot = contactFoot(job);
    foot.append(reactionBar(job));
    card.append(foot);

    // Anywhere on the card that is not itself a control opens the job.
    card.addEventListener('click', (event) => {
      if (!event.target.closest('a, button, audio, input, textarea')) openJob(job.id);
    });
    return card;
  }

  // ---------- one job, opened ----------

  let openJobId = null;

  function markViewed(id) {
    if (viewed.has(id)) return;
    viewed.add(id);
    api(`/api/jobs/${id}/view`, JSON_POST).then((result) => applyJob(result.job)).catch(() => {});
  }

  async function sendVote(id, kind) {
    if (!signedInFor('like or dislike a job')) return;
    if (votes[id]) {
      toast('You have already voted on this job.');
      return;
    }
    votes[id] = kind;
    saveStored(VOTES_KEY, votes);
    try {
      const result = await api(`/api/jobs/${id}/${kind}`, JSON_POST);
      applyJob(result.job);
      if (!result.counted) toast('A vote from your connection was already counted for this job.');
    } catch (err) {
      delete votes[id];
      saveStored(VOTES_KEY, votes);
      const job = state.jobs.find((other) => other.id === id);
      if (job) applyJob(job);
      toast(err.message);
    }
  }

  function renderComments(comments) {
    $('#comment-list').replaceChildren(...comments.map((comment) => el('li', { class: 'comment' },
      el('header', {},
        el('strong', { text: comment.name || 'Someone' }),
        el('time', { datetime: new Date(comment.created * 1000).toISOString(), 'data-created': comment.created, text: timeAgo(comment.created) })),
      el('p', { text: comment.text }))));
    $('#comment-empty').hidden = comments.length > 0;
    $('#comment-empty').textContent = 'No comments yet. Ask a question, or say you can do the job.';
  }

  function renderJobDetail(job) {
    const images = job.media.filter((m) => m.kind === 'image');
    const detail = el('div', { class: 'job-detail', 'data-cat': categoryOf(job) });
    if (job.resolved) detail.setAttribute('data-resolved', '');
    if (images.length) {
      const photos = el('div', { class: 'detail-photos' + (images.length === 1 ? ' single' : '') });
      images.forEach((image, index) => photos.append(photoButton(job, images, index, 0)));
      detail.append(photos);
    }
    detail.append(pillAndTime(job), el('h2', { id: 'job-heading', text: job.title }));
    if (job.description) detail.append(el('p', { class: 'desc', text: job.description }));
    const voice = voiceNotes(job);
    if (voice) detail.append(voice);
    if (job.area) detail.append(el('span', { class: 'place', text: '📍 ' + job.area }));
    const foot = contactFoot(job);
    foot.append(reactionBar(job));
    detail.append(foot);
    $('#job-body').replaceChildren(detail);
    $('#job-scroll').setAttribute('data-job', job.id);
    updateCounts($('#job-scroll'), job);
  }

  async function openJob(id, toComments) {
    const job = state.jobs.find((other) => other.id === id);
    if (!job) return;
    openJobId = id;
    renderJobDetail(job);
    $('#comment-list').replaceChildren();
    $('#comment-empty').hidden = false;
    $('#comment-empty').textContent = 'Loading comments…';
    commentError('');
    if (!jobDialog.open) jobDialog.showModal();
    if (location.hash !== '#job-' + id) history.replaceState(null, '', '#job-' + id);   // so the address can be shared as it is
    $('#job-scroll').scrollTop = 0;
    markViewed(id);
    try {
      const data = await api('/api/jobs/' + id);
      if (openJobId !== id) return;
      renderComments(data.job.comments || []);
      if (toComments) $('#comment-form').elements.text.focus();
    } catch (err) {
      if (openJobId === id) $('#comment-empty').textContent = 'Comments could not be loaded. ' + err.message;
    }
  }

  function commentError(message) {
    const node = $('#comment-error');
    node.textContent = message || '';
    node.hidden = !message;
  }

  async function onComment(event) {
    event.preventDefault();
    const fields = event.target.elements;
    const text = fields.text.value.trim();
    const id = openJobId;
    if (!id) return;
    if (!signedInFor('comment')) return;
    if (!text) {
      commentError('Please write something first.');
      fields.text.focus();
      return;
    }
    const button = $('#comment-submit');
    button.disabled = true;
    commentError('');
    try {
      const result = await api(`/api/jobs/${id}/comments`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: fields.name.value, text }),
      });
      rememberName(result.comment && result.comment.name);
      fields.text.value = '';
      applyJob(result.job);
      if (openJobId === id) renderComments(result.job.comments || []);
    } catch (err) {
      commentError(err.message);
    } finally {
      button.disabled = false;
    }
  }

  async function removeJob(job) {
    if (!window.confirm(`Remove “${job.title}” from the board? This can't be undone.`)) return;
    try {
      await api('/api/jobs/' + encodeURIComponent(job.id), { method: 'DELETE' });
    } catch (err) {
      toast(err.message);
      return;
    }
    if (jobDialog.open && openJobId === job.id) jobDialog.close();
    state.jobs = state.jobs.filter((other) => other.id !== job.id);
    render();
    toast('Removed from the board.');
  }

  /** The poster marks their job resolved, or open again. It moves between the board and "Resolved". */
  async function setResolved(id, resolved) {
    try {
      const result = await api(`/api/jobs/${id}/${resolved ? 'resolve' : 'reopen'}`, JSON_POST);
      applyJob(result.job);
      if (jobDialog.open && openJobId === id) renderJobDetail(result.job);
      render();
      toast(resolved ? 'Marked as resolved. You can find it under “Resolved”.' : 'Reopened. It is back on the board.');
    } catch (err) {
      toast(err.message);
    }
  }

  function isResolved(job) {
    return Boolean(job.resolved);
  }

  /** Compare for a chosen order. Every order falls back to newest first. */
  function sorter(kind) {
    const newest = (a, b) => b.created - a.created;
    const text = (a, b) => (a ? 0 : 1) - (b ? 0 : 1) || String(a).localeCompare(String(b), 'en', { sensitivity: 'base' });
    const order = Object.keys(CATEGORIES);
    if (kind === 'recent') return newest;
    if (kind === 'budget') return (a, b) => (b.budget || 0) - (a.budget || 0) || newest(a, b);   // biggest first, none last
    if (kind === 'area') return (a, b) => text(a.area, b.area) || newest(a, b);                    // A to Z, none last
    if (kind === 'category') return (a, b) => order.indexOf(categoryOf(a)) - order.indexOf(categoryOf(b)) || newest(a, b);
    return null;   // "top": keep the order the board sent
  }

  function visibleJobs() {
    const query = state.query.trim().toLowerCase();
    const jobs = state.jobs.filter((job) => {
      // "mine" and "resolved" are not categories: one is the jobs posted from
      // this browser (open or not), the other the jobs their posters have
      // marked resolved. Resolved jobs are left out everywhere else.
      if (state.category === 'mine') {
        if (!job.mine) return false;
      } else if (state.category === 'resolved') {
        if (!isResolved(job)) return false;
      } else if (isResolved(job) || (state.category !== 'all' && job.category !== state.category)) return false;
      if (!query) return true;
      const label = (CATEGORIES[job.category] || CATEGORIES.other)[1];
      return [job.title, job.description, job.area, job.contact_name, label]
        .some((text) => text && text.toLowerCase().includes(query));
    });
    const compare = sorter(state.sort);
    if (compare) jobs.sort(compare);
    // Under "My jobs" the open ones come first (the sort is stable, so each group keeps its order).
    if (state.category === 'mine') jobs.sort((a, b) => Number(isResolved(a)) - Number(isResolved(b)));
    return jobs;
  }

  // ---------- people ----------

  async function loadPeople() {
    try {
      const data = await api('/api/people');
      state.people = { people: data.people || [], you: data.you || null, total: data.total || 0, loaded: true };
    } catch (err) {
      if (!state.people.loaded) toast(err.message);
      return;
    }
    if (state.category === 'people') renderPeople();
  }

  function plural(count, one, many) {
    return `${count} ${count === 1 ? one : many}`;
  }

  function personRow(person) {
    const did = [];
    if (person.posts) did.push(plural(person.posts, 'post', 'posts'));
    if (person.comments) did.push(plural(person.comments, 'comment', 'comments'));
    if (person.likes) did.push(plural(person.likes, 'like', 'likes'));
    if (person.dislikes) did.push(plural(person.dislikes, 'dislike', 'dislikes'));
    if (person.views) did.push(plural(person.views, 'view', 'views') + ' of their posts');
    const name = el('div', { class: 'person-name' }, el('strong', { text: person.name || 'Someone' }));
    if (person.you) name.append(el('span', { class: 'pill you', text: 'You' }));
    const stats = el('div', { class: 'person-stats', text: did.join(' · ') });
    if (person.seen) {
      stats.append(did.length ? ' · active ' : 'active ',
        el('time', { datetime: new Date(person.seen * 1000).toISOString(), 'data-created': person.seen, text: timeAgo(person.seen) }));
    }
    const row = el('li', { class: 'person' },
      el('span', { class: 'rank', text: String(person.rank) }),
      el('div', { class: 'person-main' }, name, stats),
      el('div', { class: 'person-score' }, el('b', { text: String(person.score) }), el('small', { text: person.score === 1 ? 'point' : 'points' })));
    if (person.you) row.setAttribute('data-you', '');
    return row;
  }

  function renderPeople() {
    const { people, you, total, loaded } = state.people;
    const query = state.query.trim().toLowerCase();
    const shown = query ? people.filter((person) => (person.name || '').toLowerCase().includes(query)) : people;
    $('#people-list').replaceChildren(...shown.map(personRow));
    const yours = $('#people-you');
    yours.hidden = !loaded || Boolean(query);
    if (you) yours.textContent = `You are number ${you.rank} of ${total}, as “${you.name}”, with ${plural(you.score, 'point', 'points')}.`;
    else yours.textContent = 'Post a job, comment or vote, and you will appear here.';
    const empty = $('#people-empty');
    empty.hidden = shown.length > 0;
    empty.textContent = !loaded ? 'Loading…' : query ? 'Nobody by that name.' : 'Nobody yet. Be the first.';
  }

  function renderSorts() {
    const sorts = $('#sorts');
    if (!sorts.childElementCount) {
      for (const [key, label] of Object.entries(SORTS)) {
        sorts.append(el('button', { type: 'button', 'data-sort': key, text: label, onclick: () => { state.sort = key; render(); } }));
      }
    }
    for (const button of sorts.children) {
      button.setAttribute('aria-pressed', String(button.getAttribute('data-sort') === state.sort));
    }
  }

  // ---------- laying the cards out ----------
  //
  // Cards are different heights. In rows, each row would be as tall as its
  // tallest card and leave a hole under the others, so they are stacked in
  // columns instead: each card goes to whichever column is shortest so far,
  // which keeps the reading order close to left-to-right and the gap
  // between cards the same everywhere.

  const CARD_MIN_WIDTH = 310;
  const EASE = 'cubic-bezier(.2, .8, .2, 1)';
  const stillness = window.matchMedia('(prefers-reduced-motion: reduce)');

  function columnCount() {
    const style = getComputedStyle(board);
    const gap = parseFloat(style.columnGap) || 0;
    const inner = board.clientWidth - (parseFloat(style.paddingLeft) || 0) - (parseFloat(style.paddingRight) || 0);
    return Math.max(1, Math.floor((inner + gap) / (CARD_MIN_WIDTH + gap)));
  }

  function nearScreen(rect) {
    return rect.bottom > -window.innerHeight && rect.top < 2 * window.innerHeight;
  }

  function layoutBoard(wanted) {
    const animate = !stillness.matches && typeof board.animate === 'function';
    // Where each card is now, so it can glide to where it ends up.
    const before = new Map();
    if (animate) {
      for (const card of board.querySelectorAll('.card')) {
        const rect = card.getBoundingClientRect();
        if (nearScreen(rect)) before.set(card, rect);
      }
    }
    const onBoard = new Set(board.querySelectorAll('.card'));

    const count = columnCount();
    while (board.children.length < count) board.append(el('div', { class: 'board-col' }));
    while (board.children.length > count) board.lastElementChild.remove();
    const columns = Array.from(board.children);

    // A card not on the board yet has no height to go by: park it in the
    // first column (every column is the same width), then measure them all at once.
    for (const card of wanted) if (!board.contains(card)) columns[0].append(card);
    const gap = parseFloat(getComputedStyle(columns[0]).rowGap) || 0;
    const heights = wanted.map((card) => card.offsetHeight);
    const totals = columns.map(() => 0);
    const plan = columns.map(() => []);
    wanted.forEach((card, index) => {
      let shortest = 0;
      for (let i = 1; i < count; i += 1) if (totals[i] < totals[shortest] - 1) shortest = i;
      plan[shortest].push(card);
      totals[shortest] += heights[index] + gap;
    });
    // Move as little as possible, so a voice note that is playing keeps playing.
    columns.forEach((column, c) => {
      plan[c].forEach((card, index) => {
        if (column.children[index] !== card) column.insertBefore(card, column.children[index] || null);
      });
      while (column.children.length > plan[c].length) column.lastElementChild.remove();
    });

    if (!animate) return;
    let arriving = 0;
    let gliding = 0;
    for (const card of wanted) {
      if (!onBoard.has(card)) {
        // New on the board: rise into place, one after another.
        if (arriving < 14 && nearScreen(card.getBoundingClientRect())) {
          card.animate([{ opacity: 0, transform: 'translateY(16px) scale(.98)' }, { opacity: 1, transform: 'none' }],
            { duration: 460, delay: arriving * 45, easing: EASE, fill: 'backwards' });
          arriving += 1;
        }
      } else if (before.has(card) && gliding < 40) {
        // Was here already: glide from where it was to where it is now.
        const was = before.get(card);
        const now = card.getBoundingClientRect();
        const dx = was.left - now.left;
        const dy = was.top - now.top;
        if (Math.abs(dx) > 1 || Math.abs(dy) > 1) {
          card.animate([{ transform: `translate(${dx}px, ${dy}px)` }, { transform: 'none' }], { duration: 420, easing: EASE });
          gliding += 1;
        }
      }
    }
  }

  function render() {
    // "People" is not a list of jobs: it takes the board's place while chosen.
    const peopleView = state.category === 'people';
    $('#people').hidden = !peopleView;
    board.hidden = peopleView;
    $('#sorts').hidden = peopleView;
    $('#search').placeholder = peopleView ? 'Search people by name' : 'Search jobs, areas, names';
    if (peopleView) renderPeople();
    const jobs = peopleView ? [] : visibleJobs();
    const wanted = jobs.map((job) => {
      const card = cards.get(job.id);
      // Built once and reused, except when the job was resolved or reopened since.
      if (!card || card.hasAttribute('data-resolved') !== isResolved(job)) cards.set(job.id, buildCard(job));
      else updateCounts(card, job);
      return cards.get(job.id);
    });
    if (jobDialog.open && openJobId) {
      const open = state.jobs.find((job) => job.id === openJobId);
      if (open) updateCounts($('#job-scroll'), open);
    }
    if (!peopleView) layoutBoard(wanted);

    const liveIds = new Set(state.jobs.map((job) => job.id));
    for (const id of cards.keys()) if (!liveIds.has(id)) cards.delete(id);

    const empty = $('#empty');
    empty.hidden = peopleView || !state.loaded || jobs.length > 0;
    if (!empty.hidden) {
      const filtered = state.jobs.length > 0;
      const mineOnly = state.category === 'mine' && !state.query.trim();
      const resolvedOnly = state.category === 'resolved' && !state.query.trim();
      $('#empty-title').textContent = mineOnly ? 'Nothing of yours here yet' : resolvedOnly ? 'Nothing resolved yet'
        : filtered ? 'Nothing matches that' : 'The board is empty';
      $('#empty-text').textContent = mineOnly ? 'Jobs you post from this browser on this device show up here.'
        : resolvedOnly ? 'When someone marks their job as resolved, it moves here.'
        : filtered ? 'Try another search or category, or post the job yourself.' : 'Be the first to post a job.';
    }
    renderSorts();
    const open = state.jobs.filter((job) => !isResolved(job)).length;
    $('#browse').textContent = open === 1 ? 'Browse 1 job' : open ? `Browse ${open} jobs` : 'Browse the jobs';
    renderChips();
  }

  function renderChips() {
    // "All jobs" and the categories count open jobs only, to match what they show.
    const counts = { all: 0, resolved: 0, mine: state.jobs.filter((job) => job.mine).length };
    for (const job of state.jobs) {
      if (isResolved(job)) counts.resolved += 1;
      else {
        counts.all += 1;
        counts[job.category] = (counts[job.category] || 0) + 1;
      }
    }
    const chips = $('#chips');
    if (!chips.childElementCount) {
      const make = (key, text) => el('button', {
        class: 'chip', type: 'button', 'data-cat': key,
        onclick: () => {
          state.category = key;
          render();
          if (key === 'people') loadPeople();
        },
      }, text, el('span', { class: 'n' }));
      chips.append(make('all', 'All jobs'));
      chips.append(make('mine', 'My jobs'));
      chips.append(make('resolved', '✓ Resolved'));
      chips.append(make('people', '👥 People'));
      for (const [key, [icon, label]] of Object.entries(CATEGORIES)) chips.append(make(key, `${icon} ${label}`));
    }
    for (const chip of chips.children) {
      const key = chip.getAttribute('data-cat');
      chip.setAttribute('aria-pressed', String(key === state.category));
      $('.n', chip).textContent = counts[key] ? String(counts[key]) : '';
    }
  }

  async function loadJobs(quiet) {
    try {
      const data = await api('/api/jobs');
      state.jobs = data.jobs;
      const first = !state.loaded;
      state.loaded = true;
      render();
      if (first) openLinkedJob();
    } catch (err) {
      if (!quiet) toast(err.message);
    }
  }

  // ---- version and contributors (on a machine of one's own the updater writes both; on Vercel there is the version only) ----

  let runningCommit = null;

  function formIsUntouched() {
    return !state.attachments.length && !state.busy
      && !form.elements.title.value && !form.elements.description.value;
  }

  async function loadAbout() {
    let about;
    try {
      about = await api('/api/about');
    } catch (err) {
      return;
    }
    if (runningCommit && about.commit && about.commit !== runningCommit) {
      // The server moved to a newer version: pick it up, unless someone is mid-post.
      if (!postDialog.open && !lightbox.open && formIsUntouched()) window.location.reload();
      return;
    }
    runningCommit = about.commit || runningCommit;
    if (about.limits) {
      Object.assign(limits, about.limits);
      $('#attach-limit').textContent = `optional, up to ${limits.attachments}`;
      if (limits.comment_chars) $('#comment-form').elements.text.maxLength = limits.comment_chars;
    }
    const credits = $('#credits');
    const names = (about.contributors || []).map((person) => person.name);
    if (!names.length && !about.repo) {
      credits.hidden = true;
      return;
    }
    const shown = names.slice(0, 15);
    const extra = names.length - shown.length;
    credits.replaceChildren();
    if (shown.length) {
      credits.append('Open source, built by ',
        el('span', { class: 'people', text: shown.join(', ') + (extra > 0 ? ` and ${extra} more` : '') }), '. ');
    }
    if (about.commit) {
      credits.append('Version ', el('code', { text: about.commit.slice(0, 7) }));
      if (about.updated) {
        // When this version went live here: the last time the site pulled a change.
        const when = new Date(about.updated * 1000);
        credits.append(', last refreshed ',
          el('time', { datetime: when.toISOString(), text: when.toLocaleString('en-IN', { day: 'numeric', month: 'short', year: 'numeric', hour: 'numeric', minute: '2-digit' }) }),
          ' (', el('span', { 'data-created': about.updated, text: timeAgo(about.updated) }), ')');
      }
      credits.append('. ');
    }
    if (about.repo) {
      credits.append(el('a', { href: about.repo, target: '_blank', rel: 'noopener noreferrer', text: 'Contribute on GitHub' }), '.');
    }
    credits.hidden = false;
  }

  // ---------- lightbox ----------

  let lightboxImages = [];
  let lightboxIndex = 0;

  function showLightboxImage() {
    $('#lightbox-img').src = '/media/' + lightboxImages[lightboxIndex].file;
    const many = lightboxImages.length > 1;
    $('#lightbox-prev').hidden = !many;
    $('#lightbox-next').hidden = !many;
  }

  function openLightbox(images, index) {
    lightboxImages = images;
    lightboxIndex = index;
    showLightboxImage();
    lightbox.showModal();
  }

  function stepLightbox(delta) {
    lightboxIndex = (lightboxIndex + delta + lightboxImages.length) % lightboxImages.length;
    showLightboxImage();
  }

  // ---------- attachments ----------

  function formError(message) {
    const node = $('#form-error');
    node.textContent = message || '';
    node.hidden = !message;
    if (message) node.scrollIntoView({ block: 'nearest' });
  }

  function renderAttachments() {
    const list = $('#attach-list');
    list.replaceChildren(...state.attachments.map((item) => {
      const remove = el('button', { class: 'attach-remove', type: 'button', 'aria-label': 'Remove attachment', text: '×', onclick: () => {
        URL.revokeObjectURL(item.url);
        state.attachments = state.attachments.filter((other) => other !== item);
        renderAttachments();
      } });
      const preview = item.kind === 'image'
        ? el('img', { src: item.url, alt: 'Photo to attach' })
        : el('audio', { controls: true, src: item.url, 'aria-label': 'Audio to attach' });
      return el('li', { class: 'attach-item ' + item.kind }, preview, remove);
    }));
  }

  function addAttachment(kind, blob) {
    if (state.attachments.length >= limits.attachments) {
      formError(`A job can carry up to ${limits.attachments} attachments.`);
      return false;
    }
    const cap = kind === 'image' ? limits.image_mb : limits.audio_mb;
    if (blob.size > cap * MB) {
      formError(kind === 'image'
        ? `That photo is larger than ${cap} MB. Please pick a smaller one.`
        : `That audio is larger than ${cap} MB. Please pick a shorter clip.`);
      return false;
    }
    state.attachments.push({ kind, blob, url: URL.createObjectURL(blob), file: null });
    formError('');
    renderAttachments();
    return true;
  }

  async function decodeImage(file) {
    if (window.createImageBitmap) {
      try {
        return await createImageBitmap(file, { imageOrientation: 'from-image' });
      } catch (err) { /* fall through to <img> decoding */ }
    }
    const url = URL.createObjectURL(file);
    try {
      return await new Promise((resolve, reject) => {
        const img = new Image();
        img.onload = () => resolve(img);
        img.onerror = reject;
        img.src = url;
      });
    } finally {
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    }
  }

  /** Shrink photos before upload: quicker on mobile data, and it drops embedded location data. */
  /** WebP is about a third smaller than JPEG at the same look; not every browser can make it. */
  const canMakeWebp = (() => {
    try {
      return document.createElement('canvas').toDataURL('image/webp').startsWith('data:image/webp');
    } catch (err) {
      return false;
    }
  })();

  async function prepareImage(file) {
    try {
      const source = await decodeImage(file);
      const scale = Math.min(1, MAX_IMAGE_SIDE / Math.max(source.width, source.height));
      const canvas = document.createElement('canvas');
      canvas.width = Math.max(1, Math.round(source.width * scale));
      canvas.height = Math.max(1, Math.round(source.height * scale));
      const context = canvas.getContext('2d');
      context.fillStyle = '#fff';
      context.fillRect(0, 0, canvas.width, canvas.height);
      context.drawImage(source, 0, 0, canvas.width, canvas.height);
      const type = canMakeWebp ? 'image/webp' : 'image/jpeg';
      const blob = await new Promise((resolve) => canvas.toBlob(resolve, type, IMAGE_QUALITY));
      // Keep whichever is smaller: a tiny original can beat its re-encoding.
      return blob && blob.size < file.size ? blob : file;
    } catch (err) {
      return file;
    }
  }

  async function onPhotosPicked(event) {
    const files = Array.from(event.target.files || []);
    event.target.value = '';
    for (const file of files) {
      if (!addAttachment('image', await prepareImage(file))) break;
    }
  }

  function onAudioPicked(event) {
    const file = (event.target.files || [])[0];
    event.target.value = '';
    if (file) addAttachment('audio', file);
  }

  // ---------- voice recording (needs HTTPS or localhost; hidden otherwise) ----------

  const canRecord = Boolean(window.isSecureContext && window.MediaRecorder
    && navigator.mediaDevices && navigator.mediaDevices.getUserMedia);
  let recorder = null;
  let recordTimer = 0;

  function stopRecording() {
    if (recorder && recorder.state !== 'inactive') recorder.stop();
  }

  async function toggleRecording() {
    const button = $('#record');
    if (recorder) return stopRecording();
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (err) {
      formError('The microphone is not available. You can still attach an audio file.');
      return;
    }
    const chunks = [];
    const started = Date.now();
    try {
      recorder = new MediaRecorder(stream, { audioBitsPerSecond: VOICE_BITS_PER_SECOND });
    } catch (err) {
      recorder = new MediaRecorder(stream);
    }
    recorder.addEventListener('dataavailable', (event) => { if (event.data.size) chunks.push(event.data); });
    recorder.addEventListener('stop', () => {
      clearInterval(recordTimer);
      stream.getTracks().forEach((track) => track.stop());
      const type = recorder.mimeType || 'audio/webm';
      recorder = null;
      button.classList.remove('recording');
      button.textContent = '🎙️ Record voice note';
      if (chunks.length) addAttachment('audio', new Blob(chunks, { type }));
    });
    recorder.start();
    button.classList.add('recording');
    const tick = () => {
      const seconds = Math.floor((Date.now() - started) / 1000);
      button.textContent = `■ Stop · ${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
      if (seconds >= MAX_RECORD_SECONDS) stopRecording();
    };
    tick();
    recordTimer = setInterval(tick, 500);
  }

  // ---------- posting ----------

  function setBusy(busy, label) {
    state.busy = busy;
    const submit = $('#submit');
    submit.disabled = busy;
    submit.textContent = label || 'Put it on the board';
  }

  async function onSubmit(event) {
    event.preventDefault();
    if (state.busy) return;
    stopRecording();
    // Everything but the name, the type of work and the attachments is
    // required. Check in the order of the form and stop at the first gap.
    const fields = form.elements;
    // A number that got in the long way all the same ("+91 98470 12345") is sent as its ten digits.
    fields.contact.value = tenDigits(fields.contact.value) || fields.contact.value.trim();
    const budget = fields.budget.value.trim();
    const checks = [
      [fields.title, fields.title.value.trim() ? '' : 'Please say what needs doing.'],
      [fields.description, fields.description.value.trim() ? '' : 'Please describe the job: what is wrong, and anything a handyman should know.'],
      [fields.area, fields.area.value.trim() ? '' : 'Please say where the job is: the area or locality.'],
      [fields.budget, !budget ? 'Please give a budget in rupees, even a rough one.'
        : Number(budget) >= 1 ? '' : 'The budget should be a number of rupees.'],
      [fields.contact, contactProblem(fields.contact.value)],
    ];
    let firstGap = null;
    for (const [field, problem] of checks) {
      field.classList.toggle('invalid', Boolean(problem));
      if (problem && !firstGap) firstGap = [field, problem];
    }
    if (firstGap) {
      formError(firstGap[1]);
      firstGap[0].focus();
      return;
    }
    formError('');
    try {
      const pending = state.attachments.filter((item) => !item.file);
      let done = 0;
      for (const item of pending) {
        done += 1;
        setBusy(true, `Uploading ${done} of ${pending.length}…`);
        const uploaded = await api('/api/uploads', {
          method: 'POST',
          headers: { 'Content-Type': item.blob.type || 'application/octet-stream' },
          body: item.blob,
        });
        item.file = uploaded.file;
      }
      setBusy(true, 'Posting…');
      const result = await api('/api/jobs', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          title: fields.title.value,
          description: form.elements.description.value,
          category: form.elements.category.value,
          area: form.elements.area.value,
          budget: budget ? Number(budget) : null,
          contact_name: form.elements.contact_name.value,
          contact: form.elements.contact.value,
          media: state.attachments.map((item) => item.file),
        }),
      });
      state.jobs.unshift(result.job);
      state.attachments.forEach((item) => URL.revokeObjectURL(item.url));
      const usedName = result.name || result.job.contact_name;
      // The phone number is kept on this device only, to fill in next
      // time. It can be changed on any post.
      if (result.job.contact) {
        me.contact = result.job.contact;
        saveStored(ME_KEY, me);
      }
      state.attachments = [];
      renderAttachments();
      form.reset();
      me.name = '';   // so the name the board used is put back into the emptied form
      rememberName(usedName);
      form.elements.contact.value = me.contact;
      showWhoWrites();
      postDialog.close();
      state.category = 'all';
      state.query = '';
      state.sort = 'top';
      $('#search').value = '';
      render();
      window.scrollTo({ top: $('#board-top').offsetTop - 60, behavior: 'smooth' });
      toast('Your job is on the board.');
    } catch (err) {
      // An attachment the server no longer has must be uploaded again on retry.
      if (/attachment/i.test(err.message)) state.attachments.forEach((item) => { item.file = null; });
      formError(err.message);
    } finally {
      setBusy(false);
    }
  }

  // ---------- wiring ----------

  function init() {
    const select = $('#category');
    for (const [key, [icon, label]] of Object.entries(CATEGORIES)) {
      select.append(el('option', { value: key, text: `${icon} ${label}` }));
    }
    select.value = 'other';
    form.addEventListener('reset', () => setTimeout(() => { select.value = 'other'; }));

    document.querySelectorAll('[data-open-post]').forEach((button) => {
      button.addEventListener('click', () => {
        if (!signedInFor('post a job')) return;
        formError('');
        postDialog.showModal();
        form.elements.title.focus();
      });
    });
    document.querySelectorAll('dialog').forEach((dialog) => {
      dialog.addEventListener('click', (event) => {
        if (event.target === dialog || event.target.closest('[data-close]')) dialog.close();
      });
    });
    postDialog.addEventListener('close', stopRecording);
    jobDialog.addEventListener('close', () => {
      openJobId = null;
      if (JOB_LINK.test(location.hash)) history.replaceState(null, '', location.pathname + location.search);
      $('#job-body').replaceChildren(); // also stops any voice note playing in it
    });
    $('#comment-form').addEventListener('submit', onComment);
    $('#comment-form').elements.name.value = me.name;
    form.elements.contact_name.value = me.name;
    form.elements.contact.value = me.contact;
    form.elements.contact.addEventListener('input', tidyContact);
    form.elements.contact.addEventListener('paste', onContactPaste);

    $('#search').addEventListener('input', (event) => { state.query = event.target.value; render(); });
    $('#add-photos').addEventListener('click', () => $('#photo-input').click());
    $('#add-audio').addEventListener('click', () => $('#audio-input').click());
    $('#photo-input').addEventListener('change', onPhotosPicked);
    $('#audio-input').addEventListener('change', onAudioPicked);
    if (canRecord) {
      $('#record').hidden = false;
      $('#record').addEventListener('click', toggleRecording);
      $('#attach-hint').hidden = true;
    }
    form.addEventListener('submit', onSubmit);

    $('#lightbox-prev').addEventListener('click', (event) => { event.stopPropagation(); stepLightbox(-1); });
    $('#lightbox-next').addEventListener('click', (event) => { event.stopPropagation(); stepLightbox(1); });
    lightbox.addEventListener('keydown', (event) => {
      if (lightboxImages.length < 2) return;
      if (event.key === 'ArrowLeft') stepLightbox(-1);
      if (event.key === 'ArrowRight') stepLightbox(1);
    });

    $('#account').addEventListener('click', openAccount);
    accountDialog.addEventListener('close', () => { pauseWaiting(); signInReason = ''; });
    // Coming back from WhatsApp: look at once instead of at the next tick.
    document.addEventListener('visibilitychange', checkSignIn);
    // Coming back to the page after a while: the sign-in may have lapsed meanwhile.
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'visible' && account.signedIn) loadAccount();
    });
    window.addEventListener('hashchange', openLinkedJob);
    // A wider or narrower window can fit a different number of columns.
    let resizing = 0;
    window.addEventListener('resize', () => {
      clearTimeout(resizing);
      resizing = setTimeout(() => {
        if (state.category !== 'people' && columnCount() !== board.children.length) render();
      }, 120);
    });
    renderChips();
    loadJobs(false);
    loadAbout();
    loadAccount();
    setInterval(() => {
      if (document.visibilityState !== 'visible') return;
      loadAbout();
      if (!signIn) loadAccount();   // signed out from elsewhere, perhaps
    }, 5 * 60 * 1000);
    setInterval(() => {
      if (document.visibilityState !== 'visible') return;
      if (!postDialog.open && !lightbox.open) loadJobs(true);
      if (state.category === 'people') loadPeople();
      document.querySelectorAll('[data-created]').forEach((node) => {
        node.textContent = timeAgo(Number(node.getAttribute('data-created')));
      });
    }, 30000);
  }

  init();
})();
