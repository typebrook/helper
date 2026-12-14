"======================================================================
" init-config.vim
" Do some autocommand for by contexts
"======================================================================

" Unnamed Buffer {{{

" Automatically delete unnamed empty buffer when leaving
augroup DeleteUnnamedEmptBuffer!
  au!
  au BufLeave {} if getline(1, '$') == [''] | setlocal bufhidden=wipe | endif
augroup END

" }}}
" Filetype {{{

augroup InitFileTypes

  au!
  autocmd FileType vim setlocal foldmethod=marker foldlevel=0

  " Shebeng: Set filetype from shebeng {{{
  function! s:ApplyShebang()
    let l:filetype = matchstr(getline(1), '^#!.*[ /]\zs[[:alnum:]]\+$')
    let l:shebangMatch = #{ node: "javascript" }
    if l:filetype != ""
      if has_key(shebangMatch, l:filetype)
        let l:filetype = shebangMatch[l:filetype]
      endif
      execute "set filetype=".l:filetype
    endif
  endfunc
  autocmd BufReadPost * call <SID>ApplyShebang()
  " }}}
  " Conf {{{
  autocmd FileType conf set foldmethod=marker
  " }}}
  " Vim {{{

  " Help page
  autocmd BufEnter * if &filetype == 'help' | wincmd T | set buflisted nofoldenable | endif

  " quickfix: hide line number
  autocmd FileType quickfix setlocal nonumber

  " }}}
  " Shell {{{

  ""au FileType bash call InitBash()
  ""function! InitBash()
  ""  setlocal foldexpr=ShellLevel() foldmethod=expr
  ""endfunc

  ""function! ShellLevel()
  ""  let line = getline(v:lnum)
  ""  let hash_num = matchstr(line, '^\zs\s*#\ze[^!]')
  ""  if !empty(hash_num)
  ""    let foldlevel = (len(hash_num) - 1)/2 + 1
  ""    return '>'.foldlevel
  ""  else
  ""    return "="
  ""  endif
  ""endfunc
  ""function! CountSubfolds(start, end)
  ""  let count = 0
  ""  let current_level = foldlevel(a:start)
  ""  for lnum in range(a:start + 1, a:end + 1)
  ""    if foldlevel(lnum) > current_level
  ""      let count += 1
  ""    endif
  ""  endfor
  ""  return count
  ""endfunction

  ""function! MyFoldText()
  ""  let lines = v:foldend - v:foldstart + 1
  ""  let subfolds = CountSubfolds(v:foldstart, v:foldend)
  ""  return printf('%d lines, %d subfolds', lines, subfolds)
  ""endfunction
  " }}}
  " Markdown {{{

  au FileType markdown call InitMarkdownFile()
  function! InitMarkdownFile()
    setlocal wrap sw=2 ts=2
    let g:markdown_apply_heading_level = 0
    nnoremap \fl :let markdown_apply_heading_level = !markdown_apply_heading_level<CR>zX

    let b:in_frontmatter = 0
    let b:insideCodeBlock = 0
    setlocal foldexpr=MarkdownLevel() foldmethod=expr
    setlocal foldtext=MarkdownFoldTextHeading()

    call MarkdownHighlights()
  endfunc

  function! MarkdownHighlights()
    syn match MarkdownHtmlDetails '^<details>' conceal cchar=▶
    syn match MarkdownHtmlSummary '<summary>' conceal cchar= 
    syn match MarkdownHtmlSummaryEnd '</summary>' conceal
    syn match MarkdownHtmlDetailsEnd '^</details>' conceal cchar=E
  endfunc

  function! MarkdownLevel()
    let line = getline(v:lnum)

    " For frontmatter
    if v:lnum == 1 && getline(1) =~ '^---'
      let b:in_frontmatter = 1
      return '>1'
    endif
    if b:in_frontmatter
      if line =~ '^---'
        let b:in_frontmatter = 0
        return '<1'
      else
        return '='
      endif
    endif

    " Codeblock Switching
    if line =~ '^```'
      let b:insideCodeBlock = b:insideCodeBlock == 1 ? 0 : 1
    endif
    if b:insideCodeBlock == 1
      return '='
    endif

    " Fold for heading and the following contents
    let hash_num = matchstr(line, '^\zs#\+\ze\s')
    if !empty(hash_num)
      let foldlevel = g:markdown_apply_heading_level ? len(hash_num) - 1 : 1
      " HEADING
      return len(hash_num) == 1 ? 0 : '>'.foldlevel
    elseif match(line, '^----') != -1
      return "<"
    else
      " Contents
      return "="
    endif
  endfunc

  function! MarkdownFoldTextHeading()
    " For frontmatter
    if v:foldstart == 1 && getline(v:foldstart) =~ '^---'
      return '===FrontMatter==='
    endif

    " For heading, foltext()
    let origin = split(MarkdownFoldText()[2:], ' ')
    let heading = substitute(join(origin[:-3], ' '), '\#', '  ', 'g')
    let lines = origin[-2][1:]
    let fills = repeat('.', 48 - strwidth(heading) - len(lines))
    return heading.."  "..fills.."  "..lines
  endfunc

  " }}}
  " Javascript {{{

  au FileType javascript call InitJavascriptFile()
  function! InitJavascriptFile()
    setlocal wrap sw=2 ts=2
    setlocal foldexpr=JsdocLevel() foldmethod=expr foldtext=JSdocFoldText()
  endfunc

  function! JsdocLevel()
    let line = getline(v:lnum)
    let jsdoc = matchstr(line, '^\zs[ \/]*\/\*\*\ze')
    let indent = len(matchstr(line, '^\zs\s*\ze')) / 2

    if !empty(jsdoc)
      let foldlevel = indent + 1
      return '>'.foldlevel
    else
      let foldlevel = foldlevel(v:lnum - 1)
      " let lastIndent = len(matchstr(getline(v:lnum - 1), '^\zs\s*\ze')) / 2
      " let pattern = matchstr(line, '^\s*\zs[})]\+;*\ze$')
      " if !empty(line) && len(pattern) > 0 && indent + 1 == foldlevel && indent < lastIndent
      "   return "<".foldlevel
      if empty(line) && empty(getline(v:lnum - 1))
        return "<".foldlevel
      else
        return "="
      endif
    endif
  endfunc

  function! JSdocFoldText()
    let line = getline(v:foldstart)
    let message = matchstr(line, '\*\s\zs.*\ze\s\*\+/$')
    let lines = v:foldend - v:foldstart

    if empty(message)
      let line = getline(v:foldstart + 1)
      let message = "@ ".matchstr(line, '^[\* ]*\zs.*\ze')
    endif

    let comment = matchstr(line, '^\s*\zs//\ze')
    if !empty(comment)
      let message = '/** '.message.' */'
    endif

    return repeat("   ", v:foldlevel - 1).repeat(" ", 4 - len(lines)).lines." lines -- ".message
  endfunc

  " }}}
  " Makefile {{{

  " Fold each target, together with all non-empty lines right above it
  au FileType make call InitMakefile()
  function! InitMakefile()
    setlocal foldexpr=MakefileLevel() foldmethod=expr foldtext=MakefileFoldText()
  endfunc

  " Header lines: any non-empty, non-recipe line that is not itself a target
  " (comments, .PHONY, variables, ...). Folded only when a target follows.
  function! s:IsMakeHeader(line)
    if a:line !~ '\S' || a:line =~ '^\t' | return 0 | endif
    return a:line =~ '^\(#\|\.PHONY\>\)' || !s:IsMakeTarget(a:line)
  endfunc

  " Target line: 'name:' or 'name::', but not 'VAR := value' or 'VAR = a:b'
  function! s:IsMakeTarget(line)
    return a:line =~ '^[^#\t:= ][^:=]*::\?\([^=]\|$\)'
  endfunc

  function! MakefileLevel()
    let line = getline(v:lnum)
    let prevIsHeader = s:IsMakeHeader(getline(v:lnum - 1))

    if s:IsMakeHeader(line)
      " Only fold the header block when a target follows it
      let l = v:lnum + 1
      while s:IsMakeHeader(getline(l)) | let l += 1 | endwhile
      if s:IsMakeTarget(getline(l))
        return prevIsHeader ? 1 : '>1'
      endif
      return 0
    elseif s:IsMakeTarget(line)
      return prevIsHeader ? 1 : '>1'
    elseif line =~ '^\t' || line =~ '^\s*$'
      " Recipe lines and blank lines stay in current fold
      return '='
    else
      " Variables, includes, etc.
      return 0
    endif
  endfunc

  function! MakefileFoldText()
    let l = v:foldstart
    let comment = ''
    while l < v:foldend && s:IsMakeHeader(getline(l))
      if empty(comment) && getline(l) =~ '^#'
        let comment = matchstr(getline(l), '^#\+\s*\zs.*')
      endif
      let l += 1
    endwhile
    let target = matchstr(getline(l), '^[^:]*::\?')
    let lines = v:foldend - v:foldstart + 1
    let text = empty(comment) ? target : target.'  # '.comment
    return text.'  '.repeat('.', max([2, 60 - strwidth(text)])).'  '.lines.' lines'
  endfunc

  " }}}
  " HTML {{{

  " Usage: <leader>cl(ass) or <leader>id to edit html tag attribute
  function! s:ChangeAttr(pattern)
    let l:attr = matchstr(getline('.'), a:pattern.'="')
    if l:attr == ''
      let l:all_attrs = matchstr(getline('.'), '<[[:alnum:]]\+\zs\s\?[^>]*>\ze')
      execute 's/'.l:all_attrs.'/ '.a:pattern.'=""'.l:all_attrs.'/'
      noh
      normal! 0f"l
      startinsert
    else
      normal! 0
      call search(l:attr)
      normal! f"l
      noh
      startinsert
    endif
  endfunc
  autocmd FileType html,markdown,javascript nnoremap <buffer> <leader>cl :call <SID>ChangeAttr("class")<CR>
  autocmd FileType html,markdown,javascript nnoremap <buffer> <leader>id :call <SID>ChangeAttr("id")<CR>
  autocmd FileType css,javascript nnoremap <buffer> <F9> :let LINE=line(".")<CR>:silent! %!standard --stdin --fix 2>/dev/null<CR>:exe LINE<CR>
  autocmd FileType css,javascript nmap <buffer> <F8> cdg:let LINE=line(".")<CR>:%!stylelint -c scripts/stylelintrc.json --fix --stdin 2>/dev/null<CR>:exe LINE<CR>
  autocmd FileType css,javascript setlocal formatprg=prettier

  " Reload preview server
  autocmd BufWrite *.html,*.js,*.css call ReloadServer()
  function! ReloadServer()
    silent !browser-sync reload &>/dev/null
  endfunc

  " }}}
  " Mail {{{

  autocmd BufRead /tmp/mutt-* setlocal tw=72

  " }}}
  " Password {{{

  " Hide the first line of a file if editing password file
  " TODO a better way to determine a file is related to password-store, now use
  " files under /dev/shm as filter
  autocmd BufRead /dev/shm/*.txt call SetPasswordFile()
  function! SetPasswordFile()
    setlocal foldminlines=0
    setlocal foldmethod=manual
    setlocal foldtext=PasswordFoldtext()
    norm! ggzfl
  endfunc
  function! PasswordFoldtext()
    return "---Password---"
  endfunc
  " }}}

augroup END
" }}}
" Small Terminal {{{

augroup TerminalSize
  au!
  function! LayoutForSmallTerminal(bound)
    if &lines < a:bound || g:alacritty_extra_padding
      silent! set laststatus=0 showtabline=0 signcolumn=0 nowrap scrolloff=1
    else
      silent! set laststatus& showtabline=2 signcolumn& scrolloff&
    endif
  endfunc
  " autocmd VimEnter,VimResized * silent call LayoutForSmallTerminal(20)
  " autocmd VimLeave,VimSuspend * if g:alacritty_extra_padding | silent call ToggleWinPadding(100) | endif
augroup END

" }}}
" Big File {{{

augroup BigFileDisable
    autocmd!
    autocmd BufReadPre,FileReadPre * if getfsize(expand("%")) > 512 * 1024 | setlocal eventignore=all | endif
augroup END

"}}}
" X11 {{{

" Change IM to US when exit to Normal mode
autocmd InsertLeave * :silent !fcitx-remote -c &>/dev/null || true

" }}}
" TMUX {{{

" 有 tmux 何没有的功能键超时（毫秒）
if $TMUX != ''
  set ttimeoutlen=30
elseif &ttimeoutlen > 80 || &ttimeoutlen <= 0
  set ttimeoutlen=80
endif

" 防止tmux下vim的背景色显示异常
" Refer: http://sunaku.github.io/vim-256color-bce.html
if &term =~ '256color' && $TMUX != ''
  " disable Background Color Erase (BCE) so that color schemes
  " render properly when inside 256-color tmux and GNU screen.
  set t_ut=
endif


" Ref: https://gist.github.com/andersevenrud/015e61af2fd264371032763d4ed965b6
" You might have to force true color when using regular vim inside tmux as the
" colorscheme can appear to be grayscale with 'termguicolors' option enabled.
if !has('gui_running') && &term =~ '^\%(screen\|tmux\)'
  let &t_8f = "\<Esc>[38;2;%lu;%lu;%lum"
  let &t_8b = "\<Esc>[48;2;%lu;%lu;%lum"
endif
if has('termguicolors') | set termguicolors | endif

" }}}
" KeyCode {{{

"----------------------------------------------------------------------
" 终端下允许 ALT，详见：http://www.skywind.me/blog/archives/2021
" 记得设置 ttimeout （见 init-basic.vim） 和 ttimeoutlen （上面）
"----------------------------------------------------------------------
if has('nvim') == 0 && has('gui_running') == 0
  function! s:metacode(key)
    exec "set <M-".a:key.">=\e".a:key
  endfunc
  " set 0-9
  for i in range(10)
    call s:metacode(nr2char(char2nr('0') + i))
  endfor
  " set a-z A-Z
  for i in range(26)
    call s:metacode(nr2char(char2nr('a') + i))
    call s:metacode(nr2char(char2nr('A') + i))
  endfor
  for c in [',', '.', '/', ';', '{', '}']
    call s:metacode(c)
  endfor
  for c in ['?', ':', '-', '_', '+', '=', "'"]
    call s:metacode(c)
  endfor
endif

"----------------------------------------------------------------------
" 功能键终端码矫正
"----------------------------------------------------------------------
function! s:key_escape(name, code)
  if has('nvim') == 0 && has('gui_running') == 0
    exec "set ".a:name."=\e".a:code
  endif
endfunc

call s:key_escape('<F1>', 'OP')
call s:key_escape('<F2>', 'OQ')
call s:key_escape('<F3>', 'OR')
call s:key_escape('<F4>', 'OS')
call s:key_escape('<S-F1>', '[1;2P')
call s:key_escape('<S-F2>', '[1;2Q')
call s:key_escape('<S-F3>', '[1;2R')
call s:key_escape('<S-F4>', '[1;2S')
call s:key_escape('<S-F5>', '[15;2~')
call s:key_escape('<S-F6>', '[17;2~')
call s:key_escape('<S-F7>', '[18;2~')
call s:key_escape('<S-F8>', '[19;2~')
call s:key_escape('<S-F9>', '[20;2~')
call s:key_escape('<S-F10>', '[21;2~')
call s:key_escape('<S-F11>', '[23;2~')
call s:key_escape('<S-F12>', '[24;2~')

" }}}
" Others {{{
let g:ale_lint_on_save = 1
let g:ale_fix_on_save = 1

"  Missing. <C-a>/<C-x> on 007 will increment as octal. Very common silent bug.
set nrformats-=octal

" }}}
