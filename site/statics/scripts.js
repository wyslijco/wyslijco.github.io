function copyText(element) {
  const textarea = document.createElement("textarea");
  textarea.value = element.innerText;
  document.body.appendChild(textarea);
  textarea.select();
  // textarea.setSelectionRange(0, 99999); // For mobile devices
  document.execCommand("copy");
  document.body.removeChild(textarea);

  showCopyNotification(element);
}

function showCopyNotification(element) {
  const svgIcon = element.querySelector('svg');
  const originalUseHref = svgIcon.querySelector('use').getAttribute('href');
  
  // Change icon to checkmark
  svgIcon.querySelector('use').setAttribute('href', '#icon-check');
  svgIcon.style.color = '#16a34a'; // green-600
  
  // Create and show notification bubble
  const notification = document.createElement('div');
  notification.className = 'copy-notification';
  notification.textContent = 'Skopiowane!';
  
  // Position relative to the element
  element.style.position = 'relative';
  element.appendChild(notification);
  
  // Restore original icon and remove notification after 3 seconds
  setTimeout(() => {
    svgIcon.querySelector('use').setAttribute('href', originalUseHref);
    svgIcon.style.color = '';
    if (notification.parentNode) {
      notification.remove();
    }
  }, 3000);
}

function handleCopyKeydown(event, element) {
  if (event.key === 'Enter' || event.key === ' ') {
    event.preventDefault();
    copyText(element);
  }
}

function isInAppBrowser() {
  const ua = navigator.userAgent || navigator.vendor || window.opera;
  return (ua.indexOf('Instagram') > -1) || 
         (ua.indexOf('FBAN') > -1) || 
         (ua.indexOf('FBAV') > -1) ||
         (ua.indexOf('Twitter') > -1) ||
         (ua.indexOf('Line/') > -1);
}

function forceExternalBrowser(url) {
  if (isInAppBrowser()) {
    const intent = `intent://${url.replace(/^https?:\/\//, '')}#Intent;scheme=https;action=android.intent.action.VIEW;category=android.intent.category.BROWSABLE;package=com.android.chrome;end`;
    const fallback = url;
    
    if (/Android/i.test(navigator.userAgent)) {
      window.location.href = intent;
      setTimeout(() => {
        window.location.href = fallback;
      }, 500);
    } else if (/iPhone|iPad/i.test(navigator.userAgent)) {
      window.location.href = `x-web-search://?url=${encodeURIComponent(url)}`;
      setTimeout(() => {
        window.location.href = url;
      }, 500);
    } else {
      window.open(url, '_blank');
    }
    return true;
  }
  return false;
}

function showInAppBrowserBanner() {
  const banner = document.createElement('div');
  banner.className = 'in-app-browser-banner';
  banner.innerHTML = `
    <div class="banner-content-container">
      <div class="banner-icon-container">
        <svg class="banner-warning-icon" fill="currentColor">
          <use href="#icon-warning"></use>
        </svg>
      </div>
      <div class="banner-text-container">
        <p class="banner-text">
          <strong>Otwórz w przeglądarce</strong> - Aby uzyskać najlepsze doświadczenie, zalecamy otwarcie tej strony w zewnętrznej przeglądarce.
        </p>
      </div>
      <div class="banner-button-container">
        <svg class="banner-external-icon" fill="none" stroke="currentColor" stroke-width="2">
          <use href="#icon-external-link"></use>
        </svg>
      </div>
    </div>
  `;
  
  banner.addEventListener('click', function() {
    forceExternalBrowser(window.location.href);
  });
  
  const nav = document.querySelector('nav');
  nav.insertAdjacentElement('afterend', banner);
}

function shareCurrentPage() {
  // Check if Web Share API is available and we're on HTTPS (required for mobile)
  if (navigator.share && (location.protocol === 'https:' || location.hostname === 'localhost')) {
    navigator.share({
      title: document.title,
      url: window.location.href
    }).catch(err => {
      console.log('Share failed:', err);
      // Fallback if share fails
      copyUrlFallback(window.location.href);
    });
  } else {
    // For HTTP or browsers without Web Share API
    const url = window.location.href;
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(url).then(() => {
        alert('Link skopiowany do schowka!');
      }).catch(() => {
        copyUrlFallback(url);
      });
    } else {
      copyUrlFallback(url);
    }
  }
}

function copyUrlFallback(url) {
  const textarea = document.createElement('textarea');
  textarea.value = url;
  document.body.appendChild(textarea);
  textarea.select();
  try {
    document.execCommand('copy');
    alert('Link skopiowany do schowka!');
  } catch (err) {
    alert('Link: ' + url);
  }
  document.body.removeChild(textarea);
}

const PRODUCT_REPORT_FORM = Object.freeze({
  baseUrl: 'https://docs.google.com/forms/d/e/1FAIpQLSfCBEBmt9zI18izla9-yvkoCBnlz2kzS6e9FMaawSB92p8lUA/viewform?usp=pp_url',
  fields: Object.freeze({
    organizationName: 'entry.273908684',
    organizationUrl: 'entry.49634619',
    productName: 'entry.1910301271',
    productLink: 'entry.722622451'
  })
});

function setupProductReportDialog() {
  const dialog = document.querySelector('#product-report-dialog');
  if (!dialog) return;

  const productName = dialog.querySelector('#product-report-name');
  const productLink = dialog.querySelector('#product-report-link');
  const allegroButton = dialog.querySelector('#product-report-allegro');
  const formButton = dialog.querySelector('#product-report-form');
  const warningButtons = document.querySelectorAll('.product-warning-button');
  const organizationName = dialog.dataset.organizationName || '';
  let selectedProductName = '';
  let selectedProductLink = '';
  let invokingButton = null;

  function getFocusableElements() {
    return [...dialog.querySelectorAll(
      'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
    )];
  }

  function closeDialog() {
    dialog.hidden = true;
    document.body.classList.remove('overflow-hidden');
    if (invokingButton) invokingButton.focus();
  }

  function openDialog(button) {
    invokingButton = button;
    selectedProductName = button.dataset.productName || '';
    selectedProductLink = button.dataset.productLink || '';
    productName.textContent = selectedProductName;
    productLink.textContent = selectedProductLink;
    dialog.hidden = false;
    document.body.classList.add('overflow-hidden');
    dialog.querySelector('.product-report-close').focus();
  }

  function openExternal(url) {
    const externalWindow = window.open(url, '_blank', 'noopener,noreferrer');
    if (externalWindow) externalWindow.opener = null;
  }

  allegroButton.addEventListener('click', () => {
    const searchUrl = `https://allegro.pl/listing?string=${encodeURIComponent(selectedProductName)}`;
    openExternal(searchUrl);
  });

  formButton.addEventListener('click', () => {
    const canonicalUrl = document.querySelector('link[rel="canonical"]')?.href || window.location.href;
    const formUrl = new URL(PRODUCT_REPORT_FORM.baseUrl);
    const fields = PRODUCT_REPORT_FORM.fields;
    formUrl.searchParams.set(fields.organizationName, organizationName);
    formUrl.searchParams.set(fields.organizationUrl, canonicalUrl);
    formUrl.searchParams.set(fields.productName, selectedProductName);
    formUrl.searchParams.set(fields.productLink, selectedProductLink);
    openExternal(formUrl.toString());
  });

  warningButtons.forEach((button) => {
    button.addEventListener('click', () => openDialog(button));
  });

  dialog.addEventListener('click', (event) => {
    if (event.target.closest('[data-dialog-close]')) closeDialog();
  });

  dialog.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') {
      event.preventDefault();
      closeDialog();
      return;
    }

    if (event.key !== 'Tab') return;
    const focusableElements = getFocusableElements();
    if (focusableElements.length === 0) return;
    const first = focusableElements[0];
    const last = focusableElements[focusableElements.length - 1];
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  });
}

document.addEventListener('DOMContentLoaded', function() {
  setupProductReportDialog();

  if (isInAppBrowser()) {
    // Show banner for in-app browsers
    showInAppBrowserBanner();
    
    // Handle external links
    document.querySelectorAll('a[href^="http"]').forEach(function(link) {
      link.addEventListener('click', function(e) {
        e.preventDefault();
        forceExternalBrowser(this.href);
      });
    });
  }
});
