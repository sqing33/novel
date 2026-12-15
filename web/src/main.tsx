import { createRoot } from 'react-dom/client'
import { useEffect, useState } from 'react'
import { ArrowRight, BookMarked, BookPlus, BookOpenText, LibraryBig, Plus, Search, Settings2 } from 'lucide-react'
import { api, type Book } from './api'
import { BookForm, Brand, SettingsForm, Spinner, useTask } from './common'
import { ExpansionForm } from './ExpansionForm'
import { Studio } from './Studio'
import './style.css'

// Decorative ink landscape. All geometry is local so the shelf also works offline.
function Landscape() {
  return <svg className="landscape" viewBox="0 0 900 300" preserveAspectRatio="xMidYMid slice" aria-hidden="true">
    <defs>
      <linearGradient id="mist" x2="0" y2="1"><stop stopColor="#76a69b"/><stop offset="1" stopColor="#e1eae0"/></linearGradient>
      <linearGradient id="ridge" x2="0.15" y2="1"><stop stopColor="#285e5b"/><stop offset="1" stopColor="#abc8ba"/></linearGradient>
      <filter id="paper"><feTurbulence type="fractalNoise" baseFrequency=".65" numOctaves="3" stitchTiles="stitch"/></filter>
      <path id="pine" d="M0 0l-2 -21 -6 2 5 -8 -4 1 5 -9 -2 1 4 -12 5 14 -3 -2 6 10 -5 -2 7 9 -8 -3 0 20Z"/>
    </defs>
    <circle cx="615" cy="89" r="41" fill="#df8061"/>
    <path fill="url(#mist)" opacity=".7" d="M0 223L109 161 156 174 203 146 260 152 310 129 333 137 385 84 408 75 432 103 450 96 470 117 495 108 517 130 550 125 605 160 658 94 697 72 732 90 790 10 808 22 848 -3 900 37V236Z"/>
    <path fill="url(#mist)" d="M0 260L95 209 170 200 219 164 272 186 331 135 368 138 412 104 472 148 516 156 556 180 606 162 650 178 740 78 776 104 805 61 865 31 900 10V238Z"/>
    <path fill="url(#ridge)" opacity=".8" d="M0 241L103 180 183 218 282 181 340 154 368 163 389 144 430 177 509 193 551 213 0 233ZM900 36L837 58 820 94 784 83 722 152 700 154 670 185 620 199 606 208 900 225Z"/>
    <path fill="#50847a" d="M900 123L843 130 816 166 785 158 748 198 676 224 651 237 900 247Z"/>
    <g stroke="#46766a" opacity=".4"><path d="M269 238h183m16 0h51m110 16h187m-394 -2h50m-5 22h197m-159 12h48m-187 -22h72"/></g>
    <g fill="none" stroke="#305654" strokeLinecap="round" strokeWidth="2"><path d="M472 61q10 0 15 9q2 -10 14 -12m-55 27q8 1 12 7q1 -6 8 -8m47 -41q6 0 10 6q2 -7 8 -8"/></g>
    <g fill="#284d49"><path d="M514 248q35 7 71 -2l-9 8h-52zM542 248l-2 -27 5 -6 4 10 -1 23zM534 220l10 -7 11 6z"/><path stroke="#284d49" strokeWidth="1.5" d="M541 225l28 36"/></g>
    <g fill="#23554f"><path d="M900 188L816 206 779 244 721 253 672 278 612 300H900Z"/>
      {Array.from({ length: 45 }, (_, i) => <use key={i} href="#pine" transform={'translate(' + (660 + i * 6) + ' ' + (295 - i * 2.2 + Math.sin(i) * 9) + ') scale(' + (.38 + i * .02 + Math.sin(i * 11) * .28) + ')'}/>)}
    </g>
    <path fill="#193f40" d="M716 300l73 -32 37 -35 74 -15v82Z"/>
    <rect width="100%" height="100%" filter="url(#paper)" opacity=".13"/>
  </svg>
}

function Shelf({ open, settings }: { open: (id: string) => void; settings: () => void }) {
  const [books, setBooks] = useState<Book[]>([])
  const [query, search] = useState('')
  const [order, sort] = useState('recent')
  const [creating, create] = useState(false)
  const [expanding, expand] = useState(false)
  const task = useTask()
  const reload = () => task.run(async () => setBooks(await api<Book[]>('/books')))
  useEffect(() => { void reload() }, [])
  const list = books.filter(b => (b.title + b.genre).toLowerCase().includes(query.trim().toLowerCase()))
    .sort((a, b) => order === 'recent' ? b.updated.localeCompare(a.updated) : a.title.localeCompare(b.title, 'zh-CN'))
  return <div className="shelf">
    <header className="shelf-nav"><div className="wrap between"><Brand/><button className="ghost" onClick={settings}><Settings2/>模型设置</button></div></header>
    <main className="wrap">
      <section className="banner"><Landscape/><div className="banner-copy">
        <div className="eyebrow"><span className="seal">卷</span>本地小说写作台</div>
        <h1>我的书架</h1>
        <div className="row wrap-row">
          <button className="primary" onClick={() => create(true)}><Plus/>新建作品</button>
          <button onClick={() => expand(true)}><BookOpenText/>从短篇扩写</button>
        </div>
      </div></section>
      <div className="collection between"><h2><LibraryBig/>全部作品 <small>{books.length}</small></h2><div className="row filters">
        <div className="search"><Search/><input type="search" aria-label="搜索书名或题材" placeholder="搜索书名或题材" value={query} onChange={e => search(e.target.value)}/></div>
        <select aria-label="作品排序" value={order} onChange={e => sort(e.target.value)}><option value="recent">最近更新</option><option value="title">按书名</option></select>
      </div></div>
      {task.working ? <div className="empty"><Spinner/>正在整理书架…</div> : task.status ? <div className="empty">{task.status}<button onClick={reload}>重新加载</button></div> : !list.length ? <div className="empty shelf-empty">
        <i><BookPlus size={33}/></i><h3>{books.length ? '没有找到匹配的作品' : '写下第一本小说'}</h3>
        <p>{books.length ? '试试其他书名或题材。' : '从一句故事梗概开始，逐步搭建大纲、撰写章节。'}</p>
        {books.length ? <button onClick={() => search('')}>清空搜索</button> : <button className="link" onClick={() => create(true)}>创建第一本书 <ArrowRight/></button>}
      </div> : <section className="books">{list.map(b => <button key={b.id} className="book" onClick={() => open(b.id)}>
        <span className={'cover tone' + (b.title.charCodeAt(0) % 5)}><span>{b.title.slice(0, 7)}</span><BookMarked/></span>
        <span className="blurb"><strong className="truncate">{b.title}</strong><small>{b.genre || '未分类'}</small><span>{b.premise || '暂未填写故事梗概'}</span><small>{b.updated.slice(0, 10)} 更新</small></span>
      </button>)}</section>}
    </main>
    {expanding && <ExpansionForm close={() => expand(false)} done={open}/>}
    {creating && <BookForm close={() => create(false)} done={book => open(book.id)}/>}
  </div>
}

function App() {
  const [book, setBook] = useState(() => new URLSearchParams(location.search).get('book') || '')
  const [settings, showSettings] = useState(false)
  function open(id: string) {
    const url = new URL(location.href)
    url.search = ''
    if (id) url.searchParams.set('book', id)
    history.replaceState(null, '', url)
    setBook(id)
  }
  return <>{book ? <Studio key={book} id={book} back={() => open('')} settings={() => showSettings(true)}/> : <Shelf open={open} settings={() => showSettings(true)}/>}
    {settings && <SettingsForm close={() => showSettings(false)}/>}
  </>
}
createRoot(document.getElementById('root')!).render(<App/>)
