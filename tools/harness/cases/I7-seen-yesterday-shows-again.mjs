export default {
  id: 'I7', title: 'An intro seen yesterday opens again today',
  why: '"Seen" is per day: new data makes new insights.',
  tags: ['intro'],
  storage: { 'andvari.introSeen': '2000-01-01' },
  devices: ['phone'],
  run: async h => {
    await h.open();
    h.check(!(await h.eval(() => document.getElementById('intro').hidden)), 'the intro is open');
  },
};
