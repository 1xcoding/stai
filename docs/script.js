(() => {
  const button = document.querySelector('[data-copy]');
  const toast = document.querySelector('.toast');
  let timer;
  button?.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(button.dataset.copy);
      toast.textContent = 'Команды скопированы';
    } catch {
      toast.textContent = 'Не удалось скопировать. Выделите команды вручную.';
    }
    toast.classList.add('show');
    clearTimeout(timer);
    timer = setTimeout(() => toast.classList.remove('show'), 2200);
  });
})();
