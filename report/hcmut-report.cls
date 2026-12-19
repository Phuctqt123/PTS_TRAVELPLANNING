% hcmut-report.cls -- report class for HCMUT course reports.
% Rebuilt for the PTS report after Prism shut down (Dec 2026).
% Compile with XeLaTeX or Tectonic:  tectonic report.tex
\NeedsTeXFormat{LaTeX2e}
\ProvidesClass{hcmut-report}[2026/12/17 HCMUT report class]

\DeclareOption*{\PassOptionsToClass{\CurrentOption}{article}}
\ProcessOptions\relax
\LoadClass[a4paper,11pt]{article}

% ---- Fonts and language --------------------------------------------------
\RequirePackage{iftex}
\ifPDFTeX
  \RequirePackage[utf8]{inputenc}
  \RequirePackage[T5,T1]{fontenc}
  \RequirePackage{lmodern}
\else
  \RequirePackage{fontspec}% default faces are Latin Modern
\fi

% ---- Page layout ---------------------------------------------------------
\RequirePackage[a4paper,left=2.5cm,right=2cm,top=3cm,bottom=2.5cm,
                headheight=32pt,headsep=12pt]{geometry}
\RequirePackage{setspace}
\setstretch{1.1}
\setlength{\parindent}{1.2em}
\setlength{\parskip}{3pt}
\setlength{\emergencystretch}{3em}

% Let long code names and paths (\texttt{app/disc_fusion/...}) break after
% '/' and '_' instead of running into the margin (XeTeX only).
\ifXeTeX
  \XeTeXinterchartokenstate=1
  \newXeTeXintercharclass\hcmut@brk
  \XeTeXcharclass`\/=\hcmut@brk
  \XeTeXcharclass`\_=\hcmut@brk
  \XeTeXinterchartoks\hcmut@brk 0={\penalty100\relax}
\fi

% ---- Common packages used by the chapters --------------------------------
\RequirePackage{amsmath,amssymb,amsfonts}
\RequirePackage{bm}
\RequirePackage{graphicx}
\graphicspath{{graphics/}{../graphics/}}
\RequirePackage[table,dvipsnames]{xcolor}
\RequirePackage{booktabs}
\RequirePackage{listings}
\lstset{basicstyle=\ttfamily\small,breaklines=true,columns=fullflexible,
        keepspaces=true,showstringspaces=false}
\RequirePackage{fancyhdr}
\RequirePackage{lastpage}
\RequirePackage[hidelinks]{hyperref}

% ---- Cover-page fields ---------------------------------------------------
\newcommand*{\@coursename}{}
\newcommand*{\@major}{}
\newcommand*{\@committee}{}
\newcommand*{\@supervisorone}{}
\newcommand*{\@supervisortwo}{}
\newcommand*{\@studentone}{}
\newcommand*{\@studenttwo}{}
\newcommand*{\@studentthree}{}
\newcommand*{\@reporttime}{\ifcase\month\or January\or February\or March\or
  April\or May\or June\or July\or August\or September\or October\or
  November\or December\fi\ \number\year}
\newcommand*{\coursename}[1]{\renewcommand*{\@coursename}{#1}}
\newcommand*{\major}[1]{\renewcommand*{\@major}{#1}}
\newcommand*{\committee}[1]{\renewcommand*{\@committee}{#1}}
\newcommand*{\supervisorone}[1]{\renewcommand*{\@supervisorone}{#1}}
\newcommand*{\supervisortwo}[1]{\renewcommand*{\@supervisortwo}{#1}}
\newcommand*{\studentone}[1]{\renewcommand*{\@studentone}{#1}}
\newcommand*{\studenttwo}[1]{\renewcommand*{\@studenttwo}{#1}}
\newcommand*{\studentthree}[1]{\renewcommand*{\@studentthree}{#1}}
\newcommand*{\reporttime}[1]{\renewcommand*{\@reporttime}{#1}}

% ---- Header and footer ---------------------------------------------------
\pagestyle{fancy}
\fancyhf{}
\fancyhead[L]{%
  \raisebox{-0.35\height}{\includegraphics[height=24pt]{hcmut.png}}\hspace{6pt}%
  \begin{tabular}[b]{@{}l@{}}\ttfamily\small Ho Chi Minh City University of Technology\\
  \ttfamily\small Faculty of Computer Science and Engineering\end{tabular}}
\fancyfoot[L]{\ttfamily\footnotesize \@coursename}
\fancyfoot[R]{\ttfamily\footnotesize Page \thepage/\pageref*{LastPage}}
\renewcommand{\headrulewidth}{0.4pt}
\renewcommand{\footrulewidth}{0.4pt}
\fancypagestyle{plain}{}

% ---- Cover page ----------------------------------------------------------
% Layout of the original Prism cover: double frame, university lines, logo,
% course name, title, major, THESIS COMMITTEE block with ---o0o--- separator,
% place and date. Positions are measured from the top-left corner of the
% A4 page (595 x 842 pt) so the page does not depend on text flow.
\newcommand{\hcmut@at}[3]{% y (pt from the top), font, content; centred on the page
  \node[anchor=north, inner sep=0pt, align=center, font=#2] at
    ([yshift=-#1pt]current page.north) {#3};}
\newcommand{\hcmut@row}[2]{\ifx#2\@empty\else
  \makebox[100pt][l]{#1} & #2\\\fi}
\newcommand{\coverpage}{%
  \pagenumbering{Alph}%
  \begin{titlepage}
  \thispagestyle{empty}%
  \setstretch{1}%
  \begin{tikzpicture}[remember picture,overlay]
    \draw[line width=1.6pt]
      ([xshift=26pt,yshift=-34pt]current page.north west) rectangle
      ([xshift=-26pt,yshift=26pt]current page.south east);
    \draw[line width=0.5pt]
      ([xshift=31pt,yshift=-39pt]current page.north west) rectangle
      ([xshift=-31pt,yshift=31pt]current page.south east);
    \hcmut@at{123}{\fontsize{12.5}{12.5}\selectfont}{%
      Vietnam National University Ho Chi Minh City\\University of Technology}
    \hcmut@at{156}{\fontsize{12.5}{14}\selectfont}{Faculty of Computer Science and Engineering}
    \hcmut@at{200}{}{\includegraphics[height=94pt]{hcmut.png}}
    \hcmut@at{347}{\bfseries\fontsize{14.75}{23}\selectfont}{%
      \parbox{200pt}{\centering\MakeUppercase{\@coursename}}}
    \hcmut@at{419}{\bfseries\fontsize{19.9}{30}\selectfont}{%
      \parbox{400pt}{\centering\@title}}
    \hcmut@at{507}{\fontsize{11.7}{14}\selectfont}{Major: \@major}
    \node[anchor=north west, inner sep=0pt, font=\fontsize{11.75}{14}\selectfont] at
      ([xshift=145pt, yshift=-548pt]current page.north west) {%
      \renewcommand{\arraystretch}{1.46}%
      \begin{tabular}{@{}l@{}}
        \makebox[146pt][l]{\textbf{THESIS COMMITTEE:}}\@committee\\[-1pt]
        \hspace{46pt}\begin{tabular}{@{}l@{}p{216pt}@{}}
          \hcmut@row{SUPERVISOR 1:}{\@supervisorone}
          \hcmut@row{SUPERVISOR 2:}{\@supervisortwo}
          \multicolumn{2}{@{}l@{}}{\rule{0pt}{17pt}\makebox[215pt][c]{---o0o---}}\\
          \hcmut@row{STUDENT 1:}{\@studentone}
          \hcmut@row{STUDENT 2:}{\@studenttwo}
          \hcmut@row{STUDENT 3:}{\@studentthree}
        \end{tabular}
      \end{tabular}};
    \hcmut@at{757}{\fontsize{12}{14}\selectfont}{Ho Chi Minh City, \ \@reporttime}
  \end{tikzpicture}%
  \null
  \end{titlepage}%
  \pagenumbering{arabic}}
\AtEndOfClass{\RequirePackage{tikz}}
