// A made-up room, to show how one is written. No real home looks like this.
const door = (a, b, o = {}) => ({ kind: 'door', a, b, ...o }), win = (a, b, o = {}) => ({ kind: 'window', a, b, ...o });

const den = {
  // area: its Home Assistant area, or null; key: its id on the wall map ("scan:den" when only a scan knows the room)
  id: 'example_den', area: null, key: 'scan:exampleden', title: 'Example Den', symbol: 'books.vertical', height: 2.5,
  cam: 'sw',            // the corner the phone's camera looks from: the two walls there are left out
  seed: 5, crown: true, also: [],
  outline: [[0, 0], [4, 0], [4, 3.4], [0, 3.4]],
  colors: { wall: '#b9c4bd', trim: '#f1eee6', door: '#f4f1ea' }, floor: { kind: 'wood', color: '#a87b4c' },
  // Openings go along the outline, in the same metres.
  openings: [win([1.3, 0], [2.7, 0], { low: 0.8, top: 2.1 }), door([4, 2.3], [4, 3.1])],
  build(R) {
    R.device('lamp', { label: 'Lamp', entities: ['light.example_lamp'] });
    R.rug({ x: 2, z: 1.8, w: 2.2, d: 1.5, color: '#7d4038' });
    R.bed({ x: 1.05, z: 1.2, dir: 's', w: 1.4, d: 2.0, frame: '#5e3b24', headboard: 'none', duvet: '#4f6b7c', pillows: ['#f6f2ea'] });
    R.lamp({ x: 2.1, z: 0.35, h: 1.5, dev: 'lamp' });
    R.tufted({ x: 3.3, z: 0.9, dir: 'w', color: '#25808a' });
    R.picture({ x: 4, z: 1.2, dir: 'w', w: 0.8, h: 0.6, y: 1.5, frame: '#38241a', art: ['#c9962f', '#4f6b7c', '#e6dcc8'] });
  },
};

export const ROOMS = [den];
