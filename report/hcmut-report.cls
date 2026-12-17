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
\newcommand{\@coverrow}[2]{\ifx#2\@empty\else\textbf{#1} & #2\\\fi}
\newcommand{\coverpage}{%
  \pagenumbering{Alph}%
  \begin{titlepage}
  \newgeometry{margin=2cm}
  \begin{tikzpicture}[remember picture,overlay]
    \draw[line width=1.2pt,color=blue!55!black]
      ([xshift=1.2cm,yshift=-1.2cm]current page.north west) rectangle
      ([xshift=-1.2cm,yshift=1.2cm]current page.south east);
  \end{tikzpicture}%
  \centering
  \vspace*{1.2cm}
  {\bfseries\large VIETNAM NATIONAL UNIVERSITY -- HO CHI MINH CITY\\[2pt]
   HO CHI MINH CITY UNIVERSITY OF TECHNOLOGY\\[2pt]
   FACULTY OF COMPUTER SCIENCE AND ENGINEERING\par}
  \vspace{0.8cm}
  \includegraphics[width=3cm]{hcmut.png}\par
  \vspace{0.8cm}
  {\bfseries\Large \MakeUppercase{\@major}\par}
  \vspace{0.3cm}\rule{\linewidth}{0.4pt}\par\vspace{0.5cm}
  {\bfseries\Large \MakeUppercase{\@coursename}\par}
  \vspace{0.7cm}
  {\bfseries\LARGE\setstretch{1.15}\@title\par}
  \vspace{0.6cm}\rule{\linewidth}{0.4pt}\par\vspace{0.8cm}
  {\large
  \begin{tabular}{@{}l@{\hspace{1.2em}}l@{}}
    \textbf{Supervisor:} & \@supervisorone\\
    \ifx\@supervisortwo\@empty\else & \@supervisortwo\\\fi
    \textbf{Students:} & \@studentone\\
    \ifx\@studenttwo\@empty\else & \@studenttwo\\\fi
    \ifx\@studentthree\@empty\else & \@studentthree\\\fi
  \end{tabular}\par}
  \vfill
  {\bfseries HO CHI MINH CITY, \MakeUppercase{\@reporttime}\par}
  \vspace*{0.8cm}
  \restoregeometry
  \end{titlepage}%
  \pagenumbering{arabic}}
\AtEndOfClass{\RequirePackage{tikz}}
