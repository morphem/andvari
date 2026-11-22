// Emulates a hidden tab: document.hidden is a getter the page reads on "visibilitychange".
const hide = hidden => {
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden });
  document.dispatchEvent(new Event('visibilitychange'));
};

export default {
  id: 'R1', title: 'The digital rain runs behind the open intro only: not when closed, hidden, or in the light theme',
  why: 'A decoration must not cost battery. No frame may be scheduled when nobody can see it.',
  tags: ['theme', 'rain', 'smoke'],
  run: async h => {
    await h.open();
    await h.waitFor(() => rain.running, null, 'the rain runs behind the open intro');
    const box = await h.page.locator('#rain').boundingBox();
    h.check(box && box.width > 200 && box.height > 150, 'the rain canvas covers the intro', box);
    await h.shot('rain');
    await h.eval(hide, true);
    await h.waitFor(() => !rain.running, null, 'a hidden tab stops it');
    await h.eval(hide, false);
    await h.waitFor(() => rain.running, null, 'a visible tab starts it again');
    await h.click('#skip');
    await h.waitFor(() => !rain.running, null, 'closing the intro stops it');
    await h.click('#theme');
    await h.click('#replay');
    await h.waitFor(() => !document.getElementById('intro').hidden, null, 'the intro is open again');
    h.check(!(await h.eval(() => rain.running)), 'the light theme has no rain');
    await h.click('#theme');
    await h.waitFor(() => rain.running, null, 'back to dark, the rain runs');
  },
};
