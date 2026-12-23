/**
 * Drag to reorder the children of a container. Works for lists and grids.
 *
 * Children that can move carry data-id and draggable="true". The order is
 * reported once, when the item is dropped; dropping outside the container or
 * pressing Escape puts it back.
 */
export function makeSortable(container, { onReorder, onEnd = () => {} }) {
  let dragged = null;
  let before = null;

  const movable = () => [...container.querySelectorAll('[data-id][draggable="true"]')];
  const ids = () => movable().map(node => node.dataset.id);

  container.addEventListener('dragstart', (e) => {
    dragged = e.target.closest('[data-id][draggable="true"]');
    if (!dragged) return;
    before = movable();
    e.dataTransfer.effectAllowed = 'move';
    e.dataTransfer.setData('text/plain', dragged.dataset.id);
    // After the browser has taken its picture of the item for the pointer.
    requestAnimationFrame(() => dragged && dragged.classList.add('dragging'));
  });

  container.addEventListener('dragover', (e) => {
    if (!dragged) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = 'move';
    const target = e.target.closest('[data-id][draggable="true"]');
    if (!target || target === dragged || !container.contains(target)) return;
    const nodes = movable();
    // Past the target in the direction of travel, so it steps out of the way.
    if (nodes.indexOf(dragged) < nodes.indexOf(target)) target.after(dragged);
    else target.before(dragged);
  });

  container.addEventListener('drop', (e) => {
    if (dragged) e.preventDefault();
  });

  container.addEventListener('dragend', (e) => {
    if (!dragged) return;
    dragged.classList.remove('dragging');
    dragged = null;
    const oldIds = before.map(node => node.dataset.id);
    const newIds = ids();
    if (e.dataTransfer.dropEffect === 'none') {
      const parent = before[0].parentElement;
      before.forEach(node => parent.append(node));
    } else if (newIds.join() !== oldIds.join()) {
      onReorder(newIds);
    }
    before = null;
    onEnd();
  });

  return {
    /** The page must not redraw the container while this is true. */
    get dragging() { return dragged !== null; },
    /** Move one item by a step, for the arrow buttons. */
    step(id, by) {
      const order = ids();
      const from = order.indexOf(id);
      const to = from + by;
      if (from < 0 || to < 0 || to >= order.length) return;
      order.splice(to, 0, ...order.splice(from, 1));
      onReorder(order);
    },
  };
}
