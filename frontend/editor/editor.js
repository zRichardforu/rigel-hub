import {EditorView, basicSetup} from 'codemirror';
import {cpp} from '@codemirror/lang-cpp';
import {python} from '@codemirror/lang-python';
import {javascript} from '@codemirror/lang-javascript';
import {json} from '@codemirror/lang-json';
import {markdown} from '@codemirror/lang-markdown';
window.RigelCodeEditor = (parent, text, path, changed) => {
  const ext = path.split('.').pop().toLowerCase();
  const language = ['c','cc','cpp','h','hpp'].includes(ext) ? cpp() : ext === 'py' ? python() : ['js','ts'].includes(ext) ? javascript({typescript: ext === 'ts'}) : ext === 'json' ? json() : ext === 'md' ? markdown() : [];
  const view = new EditorView({doc: text, parent, extensions: [basicSetup, language,
    EditorView.lineWrapping,
    EditorView.theme({'&': {height: '100%', color: 'inherit', backgroundColor: 'transparent'}, '.cm-scroller': {overflow: 'auto', fontSize: '13px'}, '.cm-gutters': {backgroundColor: 'transparent', color: '#888'}, '.cm-content': {minHeight: '240px'}, '&.cm-focused': {outline: 'none'}}),
    EditorView.updateListener.of(update => {if (update.docChanged) changed(view.state.doc.toString());})]});
  return {value: () => view.state.doc.toString(), destroy: () => view.destroy(), focus: () => view.focus()};
};
