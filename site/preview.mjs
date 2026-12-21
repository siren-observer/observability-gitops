import {signals} from './signals.mjs';
const source = document.querySelector('#declaration');
const result = document.querySelector('#advice');
function render() {
  result.replaceChildren();
  try {
    if (source.value.length > 256000) throw Error();
    const plan = signals(JSON.parse(source.value));
    for (const [key, title] of [['platform','Cluster baseline'],['instrumentation','Application instrumentation'],['checks','Verify before enabling']]) {
      if (!plan[key].length) continue;
      const heading = document.createElement('h3'), list = document.createElement('ul');
      heading.textContent = title;
      for (const text of plan[key]) {
        const item = document.createElement('li');
        item.textContent = text;
        list.append(item);
      }
      result.append(heading,list);
    }
  } catch {
    result.textContent = 'Enter a valid workload, Service, List or supported Catalog interface declaration as JSON (up to 256k characters).';
  }
}
source.addEventListener('input',render);
render();
