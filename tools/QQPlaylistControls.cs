// QQ Music's TXGuiFoundation publishes its custom controls through MSAA.
// The operation is deliberately limited to the user's named playlist.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;
using System.Runtime.InteropServices;
using System.Threading;
using Accessibility;

public static class MikuQQPlaylist
{
    public static string Stage { get; private set; }
    static readonly List<string> trail=new List<string>();
    public static string Trail { get { return String.Join(",",trail.ToArray()); } }
    static void Mark(string phase) { if(trail.Count<32 && !trail.Contains(phase)) trail.Add(phase); }
    // Oleaut32 translates several standard HRESULTs into managed exceptions.
    // Optional or stale per-element properties may disappear mid-transition.
    static bool MissingProperty(Exception error) {
        return error is COMException || error is NotImplementedException ||
               error is InvalidComObjectException || error is ArgumentException ||
               error is InvalidCastException;
    }
    static string Playlist = "Miku";
    const string PlayAll = "播放全部", Created = "自建歌单", Saved = "收藏歌单";
    const string CollapseDetails = "收起歌曲详情页";
    static readonly string[] FullLibrary = {"退出精简模式","退出迷你模式","返回主界面","打开主界面",
        "切换完整模式","切换到完整模式","切换到标准模式","恢复标准模式","切换到正常模式"};
    const int Text = 41, Button = 43;
    [StructLayout(LayoutKind.Sequential)] internal struct Pt { public int x, y; }
    [StructLayout(LayoutKind.Sequential)] internal struct Box {
        public int x, y, right, bottom;
        public int Width { get { return right-x; } }
        public int Height { get { return bottom-y; } }
        public Pt Center { get { return new Pt { x=x+Width/2, y=y+Height/2 }; } }
        public bool Contains(Pt p) { return p.x>=x && p.x<right && p.y>=y && p.y<bottom; }
    }
    [StructLayout(LayoutKind.Sequential)] struct MonitorInfo { public int size; public Box monitor, work; public int flags; }
    [DllImport("oleacc.dll")] static extern int AccessibleObjectFromWindow(IntPtr hwnd, int obj, ref Guid cls,
        [MarshalAs(UnmanagedType.Interface)] out IAccessible accessible);
    [DllImport("oleacc.dll")] static extern int AccessibleChildren(IAccessible parent, int start, int count,
        [Out, MarshalAs(UnmanagedType.LPArray, SizeParamIndex=2)] object[] children, out int found);
    [DllImport("user32.dll")] static extern IntPtr SetThreadDpiAwarenessContext(IntPtr context);
    [DllImport("user32.dll")] static extern uint GetDpiForWindow(IntPtr window);
    [DllImport("user32.dll")] static extern IntPtr MonitorFromWindow(IntPtr window, uint flags);
    [DllImport("user32.dll")] static extern bool GetMonitorInfo(IntPtr monitor, ref MonitorInfo info);
    [DllImport("user32.dll")] static extern IntPtr ChildWindowFromPointEx(IntPtr parent, Pt pt, uint flags);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h,out uint process);
    [DllImport("user32.dll")] static extern bool GetClientRect(IntPtr h,out Box area);
    [DllImport("user32.dll")] static extern IntPtr GetWindowDpiAwarenessContext(IntPtr h);
    [DllImport("user32.dll")] static extern bool PhysicalToLogicalPointForPerMonitorDPI(IntPtr h,ref Pt point);
    [DllImport("user32.dll")] static extern IntPtr GetAncestor(IntPtr h, uint flags);
    [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr h, out Box area);
    [DllImport("user32.dll")] static extern bool ScreenToClient(IntPtr h, ref Pt pt);
    [DllImport("user32.dll")] static extern bool IsIconic(IntPtr h);
    [DllImport("user32.dll")] static extern bool ShowWindowAsync(IntPtr h, int command);
    [DllImport("user32.dll",SetLastError=true)] static extern bool PostMessage(IntPtr h,uint msg,IntPtr w,IntPtr l);

    public static IntPtr MainWindow()
    {
        int currentSession = Process.GetCurrentProcess().SessionId;
        foreach (var p in Process.GetProcessesByName("QQMusic")) {
            using (p) {
                try { if (p.SessionId == currentSession && p.MainWindowHandle != IntPtr.Zero) return p.MainWindowHandle; }
                catch (InvalidOperationException) { /* Client restarted. */ }
            }
        }
        return IntPtr.Zero;
    }

    internal class Node
    {
        public string name;
        public int role;
        public int[] path;
        public Box area;
        public IAccessible accessible;
        public int child, state;
    }
    internal class Page
    {
        public readonly List<Node> elements = new List<Node>();
        // Only anonymous text fingerprints in the rail are retained to detect
        // the end of a virtualized page. No titles are persisted or returned.
        readonly List<Node> railText = new List<Node>();
        Box window;
        Node railBranch;
        int visited;
        public static Page Read(IntPtr window, Node previousAnchor)
        {
            var page = new Page();
            page.railBranch=previousAnchor;
            GetWindowRect(window,out page.window);
            var iid = typeof(IAccessible).GUID;
            IAccessible root;
            if (AccessibleObjectFromWindow(window, -4, ref iid, out root) >= 0 && root != null)
                page.Walk(root, 0, new List<int>());
            return page;
        }
        void Walk(IAccessible item, int child, List<int> path)
        {
            if (++visited > 12000 || path.Count > 40) return;
            try {
                // TXGuiFoundation leaves the entire library subtree in MSAA
                // behind the immersive player. Its descendants report normal
                // state; only the parent pane marks them invisible.
                int state=Convert.ToInt32(item.get_accState(child));
                if ((state&32768)!=0) return;
                string name = item.get_accName(child) ?? "";
                Node created = railBranch;
                bool landmark = name==Playlist || name==PlayAll || name==Created || name==Saved ||
                    name==CollapseDetails || FullLibrary.Contains(name) ||
                    name=="编辑" || name=="编辑歌单" || name.StartsWith("精心完善歌单信息", StringComparison.Ordinal) ||
                    name.StartsWith("最近播放", StringComparison.Ordinal) || name.StartsWith("本地和下载", StringComparison.Ordinal);
                // QQ walks the sidebar before the content pane. Only examine
                // sibling text in that branch, never the large song table.
                bool inRail = !landmark && name.Length>0 && created!=null && path.Count>=4 &&
                              SharedBranch(created.path,path)>=Math.Max(3,created.path.Length-5);
                if (landmark || inRail) {
                    int x,y,w,h;
                    item.accLocation(out x,out y,out w,out h,child);
                    if (w>0 && h>0) {
                        var node = new Node { name=landmark?name:null, role=Convert.ToInt32(item.get_accRole(child)),
                            path=path.ToArray(), area=new Box{x=x,y=y,right=x+w,bottom=y+h} };
                        if(landmark) {
                            node.accessible=item; node.child=child; node.state=state;
                            elements.Add(node);
                            if(name==Created) railBranch=node;
                        }
                        if ((inRail || name==Playlist) && node.role==Text) {
                            var row=new Node {child=name.GetHashCode(), area=node.area, path=node.path};
                            railText.Add(row);
                        }
                    }
                }
            } catch (Exception error) { if(!MissingProperty(error)) throw; }
            if (child != 0) return;
            int count;
            try { count = Math.Min(1024, item.accChildCount); }
            catch (Exception error) { if(!MissingProperty(error)) throw; return; }
            if (count <= 0) return;
            var children = new object[count];
            int got;
            if (AccessibleChildren(item,0,count,children,out got) < 0) return;
            for (int i=0; i<got && visited<12000; i++) {
                var accessible = children[i] as IAccessible;
                int id = children[i] is int ? (int)children[i] : 0;
                if (accessible == null && id>0) {
                    try { accessible = item.get_accChild(id) as IAccessible; }
                    catch (Exception error) { if(!MissingProperty(error)) throw; }
                }
                path.Add(i);
                if (accessible != null) Walk(accessible,0,path);
                else if (id>0) Walk(item,id,path);
                path.RemoveAt(path.Count-1);
            }
        }
        static int SharedBranch(IList<int> a, IList<int> b) {
            int i=0;
            while (i<a.Count && i<b.Count && a[i]==b[i]) i++;
            return i;
        }
        static int SharedBranch(Node a, Node b) { return SharedBranch(a.path,b.path); }
        public Node RailAnchor() {
            return elements.FirstOrDefault(n=>n.name==Created) ?? elements.FirstOrDefault(n=>
                (n.name.StartsWith("最近播放",StringComparison.Ordinal)||n.name.StartsWith("本地和下载",StringComparison.Ordinal))
                && n.area.Center.x<window.x+window.Width/3);
        }
        public int Signature(Node anchor, bool headerPresent, out int visibleRows) {
            unchecked {
                int fingerprint=17;
                visibleRows=0;
                if(anchor!=null) {
                    foreach(var row in railText.Where(n=>n.area.Center.x<=anchor.area.right+anchor.area.Width &&
                            (!headerPresent || n.area.Center.y>anchor.area.Center.y) && window.Contains(n.area.Center))) {
                        fingerprint=31*fingerprint+row.child;
                        fingerprint=31*fingerprint+row.area.y;
                        visibleRows++;
                    }
                    fingerprint=31*fingerprint+anchor.area.y;
                }
                return fingerprint;
            }
        }
        public bool SavedSelected() {
            return elements.Any(n=>n.name==Saved && (n.state&(2|8|16))!=0);
        }
        public Node[] Sidebar(Node previousTab, out Node tab)
        {
            tab=elements.FirstOrDefault(n=>n.role==Button && n.name==Created);
            Node other=elements.FirstOrDefault(n=>n.role==Button && n.name==Saved);
            Node first=tab ?? previousTab;
            if(first==null || (previousTab==null && other==null)) return new Node[0];
            int left=first.area.x-first.area.Width;
            int right=other==null ? first.area.right+2*first.area.Width : other.area.right+first.area.Width/2;
            return elements.Where(n=>n.role==Text && n.name==Playlist &&
                n.area.Center.x>=left && n.area.Center.x<=right &&
                SharedBranch(n,first)>=Math.Max(3,first.path.Length-5)).ToArray();
        }
        public Node[] LibraryNavigation() {
            return elements.Where(n=>n.role==Button && (n.name==CollapseDetails || FullLibrary.Contains(n.name))).ToArray();
        }
        public Node ConfirmedPlay(bool requireOwner)
        {
            var pairs = (from title in elements where title.name==Playlist && title.role==Text
                         from play in elements where play.name==PlayAll && play.role==Button
                         let shared = SharedBranch(title,play)
                         where shared>=3 && title.path.Length-shared<=3 && play.path.Length-shared<=3 &&
                               title.area.Center.y<play.area.Center.y &&
                               Math.Abs(title.area.x-play.area.x)<play.area.Width &&
                               (!requireOwner || elements.Any(n=>(n.name=="编辑" || n.name=="编辑歌单" ||
                                 n.name.StartsWith("精心完善歌单信息",StringComparison.Ordinal)) && SharedBranch(n,title)>=shared-1))
                         select play).Distinct().ToArray();
            return pairs.Length==1 ? pairs[0] : null;
        }
    }

    static bool SameControl(IAccessible item, int child, Node target)
    {
        if(item.get_accName(child)!=target.name || Convert.ToInt32(item.get_accRole(child))!=target.role)
            return false;
        int x,y,w,h;
        item.accLocation(out x,out y,out w,out h,child);
        return Math.Abs(x-target.area.x)<=2 && Math.Abs(y-target.area.y)<=2 &&
               Math.Abs(w-target.area.Width)<=2 && Math.Abs(h-target.area.Height)<=2;
    }
    static bool Matches(IAccessible root, Pt test, Node target)
    {
        // QQ's accHitTest returns one child per call. Walk from the live
        // client root so a hidden pane or a different page cannot authorize a click.
        try {
            var current=root;
            for(int depth=0; depth<45 && current!=null; depth++) {
                object hit=current.accHitTest(test.x,test.y);
                if(hit is int) return SameControl(current,(int)hit,target);
                var next=hit as IAccessible;
                if(next==null) break;
                if(SameControl(next,0,target)) return true;
                if(Object.ReferenceEquals(next,current)) break;
                current=next;
            }
        } catch(Exception error) { if(!MissingProperty(error)) throw; }
        return false;
    }
    static IntPtr OwnedReceiver(IntPtr main, Pt screen)
    {
        uint owner;
        if(GetWindowThreadProcessId(main,out owner)==0 || owner==0 || IsIconic(main)) return IntPtr.Zero;
        var hwnd=main;
        // Unlike desktop WindowFromPoint this traversal ignores other applications.
        for(int depth=0; depth<16; depth++) {
            Pt client=screen;
            Box bounds;
            if(!ScreenToClient(hwnd,ref client) || !GetClientRect(hwnd,out bounds) || !bounds.Contains(client))
                return IntPtr.Zero;
            IntPtr child=ChildWindowFromPointEx(hwnd,client,1|2|4);
            if(child==IntPtr.Zero || child==hwnd) return hwnd;
            uint childOwner;
            if(GetAncestor(child,2)!=main || GetWindowThreadProcessId(child,out childOwner)==0 || childOwner!=owner)
                return IntPtr.Zero;
            hwnd=child;
        }
        return IntPtr.Zero;
    }
    static bool Locate(IntPtr main, Node target, out IntPtr handle, out Pt point)
    {
        point=target.area.Center;
        handle=OwnedReceiver(main,point);
        if(handle==IntPtr.Zero) { Mark("outside"); return false; }
        var iid=typeof(IAccessible).GUID;
        IAccessible root;
        if(AccessibleObjectFromWindow(main,-4,ref iid,out root)<0 || root==null) return false;
        // QQ 22.82 reports physical accLocation rectangles but hit-tests
        // at 96 DPI (including when the app is completely occluded).
        double ratio=96.0/Math.Max(96,(int)GetDpiForWindow(main));
        var info=new MonitorInfo {size=Marshal.SizeOf(typeof(MonitorInfo))};
        if(ratio!=1 && GetMonitorInfo(MonitorFromWindow(main,2),ref info)) {
            Pt logical=new Pt{x=info.monitor.x+(int)Math.Round((point.x-info.monitor.x)*ratio),
                              y=info.monitor.y+(int)Math.Round((point.y-info.monitor.y)*ratio)};
            if(Matches(root,logical,target)) { Mark("hit.scaled"); return true; }
        }
        if(Matches(root,point,target)) { Mark("hit.native"); return true; }
        Mark("hit.miss");
        return false;
    }
    static bool MessagePoint(IntPtr handle, ref Pt point, bool client)
    {
        // Message lParam uses the receiving HWND's DPI context. Leave MSAA
        // queries in per-monitor physical coordinates.
        if(!PhysicalToLogicalPointForPerMonitorDPI(handle,ref point)) return false;
        if(!client) return true;
        var old=SetThreadDpiAwarenessContext(GetWindowDpiAwarenessContext(handle));
        try { return ScreenToClient(handle,ref point); }
        finally { if(old!=IntPtr.Zero) SetThreadDpiAwarenessContext(old); }
    }
    static IntPtr Packed(Pt p) { return new IntPtr((p.x & 65535) | ((p.y & 65535)<<16)); }
    static bool Post(IntPtr h, uint msg, int w, Pt p, string operation)
    {
        if(PostMessage(h,msg,new IntPtr(w),Packed(p))) return true;
        int win32=Marshal.GetLastWin32Error();
        Mark(operation+".err"+win32);
        return false;
    }
    static bool Click(IntPtr main, Node target)
    {
        IntPtr hwnd; Pt point;
        if (!Locate(main,target,out hwnd,out point) || !MessagePoint(hwnd,ref point,true)) return false;
        return Activate(main,hwnd,point,target);
    }
    static bool Activate(IntPtr main, IntPtr hwnd, Pt point, Node target)
    {
        string verb=null;
        try { verb=target.accessible.get_accDefaultAction(target.child); }
        catch(Exception error) { if(!MissingProperty(error)) throw; }
        if (!String.IsNullOrEmpty(verb)) {
            string[] allowed = target.name==Playlist ? new[]{"打开","选择","open","select"} :
                new[]{"打开","选择","单击","按下","播放","open","select","click","press","play"};
            if (allowed.Contains(verb.Trim(),StringComparer.OrdinalIgnoreCase)) {
                try { target.accessible.accDoDefaultAction(target.child); Mark("invoke"); return true; }
                catch(NotImplementedException) { /* Try the verified target window below. */ }
                catch(COMException e) {
                    // E_NOTIMPL permits the HWND fallback. Any other failure
                    // may be a lost acknowledgement after a completed action.
                    if(e.ErrorCode!=unchecked((int)0x80004001)) return false;
                }
            }
        }
        // TXGuiFoundation may pump its input queue or synchronously call back
        // during a mouse press. Put the complete sequence in its *own* queue.
        // Synchronous SendMessageTimeout can time out between down and up.
        if(OwnedReceiver(main,target.area.Center)!=hwnd) { Mark("hwnd.changed"); return false; }
        string action=target.name==PlayAll ? "play" : target.name==Playlist ? "row" :
                      target.name==Created ? "tab" : "view";
        Mark(action+".post");
        if(!Post(hwnd,0x200,0,point,action+".move") || !Post(hwnd,0x201,1,point,action+".down")) return false;
        if(Post(hwnd,0x202,0,point,action+".up")) return true;
        // An accepted down followed by a rejected up is not safe to replay.
        PostMessage(hwnd,0x1F,IntPtr.Zero,IntPtr.Zero); // WM_CANCELMODE
        return false;
    }
    static bool RevealPlaylistHeader(IntPtr main)
    {
        Box window;
        if(!GetWindowRect(main,out window)) return false;
        var point=new Pt{x=window.x+window.Width*2/3,y=window.y+window.Height/2};
        IntPtr child=OwnedReceiver(main,point);
        return child!=IntPtr.Zero && MessagePoint(child,ref point,false) && Post(child,0x20A,600<<16,point,"header.scroll");
    }
    static bool ScrollSidebar(IntPtr main, Node anchor, int direction)
    {
        Box window;
        if (!GetWindowRect(main,out window)) return false;
        Pt p=new Pt{x=anchor.area.Center.x, y=window.y+window.Height*2/3};
        IntPtr child=OwnedReceiver(main,p);
        if (child==IntPtr.Zero || !MessagePoint(child,ref p,false)) return false;
        return Post(child,0x20A,(direction*360)<<16,p,"rail.wheel");
    }
    static int Toward(IntPtr window, Node target) {
        Box area;
        GetWindowRect(window,out area);
        return target.area.Center.y<area.y+area.Height/2 ? 1 : -1;
    }

    static bool RevealDetailsButton(IntPtr main, Node collapse)
    {
        // QQ animates both toolbars off the viewport while lyrics are on
        // screen. Move **only inside the QQ window's message queue** to the
        // corresponding toolbar edge and re-query the named collapse control.
        Box area;
        if(!GetWindowRect(main,out area) || area.Height<100) return false;
        var point=collapse.area.Center;
        int inset=Math.Max(12,collapse.area.Height/2);
        point.x=Math.Max(area.x+inset,Math.Min(area.right-inset,point.x));
        point.y=point.y<area.y+area.Height/2 ? area.y+inset+8 : area.bottom-inset-8;
        IntPtr target=OwnedReceiver(main,point);
        if(target==IntPtr.Zero || !MessagePoint(target,ref point,true)) return false;
        return Post(target,0x200,0,point,"view.hover");
    }

    static bool CloseVerifiedDetails(IntPtr main)
    {
        // Equivalent to Escape in the confirmed song-details page. Post to
        // QQ's GUI message queue so its own key accelerator is evaluated.
        return PostMessage(main,0x100,new IntPtr(27),new IntPtr(0x10001)) &&
               PostMessage(main,0x101,new IntPtr(27),new IntPtr(unchecked((int)0xC0010001)));
    }
    // Search down from the current viewport, then scan back up. Two
    // identical snapshots at an end allow an asynchronously scrolling
    // client to publish its final batch of virtualized rows.
    internal sealed class RailSearch
    {
        int direction=-1, steps, unchanged;
        int? previous;
        public int Next(int fingerprint) {
            unchanged=previous==fingerprint ? unchanged+1 : 0;
            previous=fingerprint;
            if(unchanged>=2 || steps>=24) {
                if(direction==1) return 0;
                direction=1; steps=0; unchanged=0; previous=null;
            }
            steps++;
            return direction;
        }
    }

    public static string Run(IntPtr main, bool inspectOnly, bool navigateOnly)
    {
        return Run(main, inspectOnly, navigateOnly, "Miku");
    }

    public static string Run(IntPtr main, bool inspectOnly, bool navigateOnly, string playlistName)
    {
        Playlist = string.IsNullOrWhiteSpace(playlistName) ? "Miku" : playlistName.Trim();
        Stage="window.prepare";
        trail.Clear();
        SetThreadDpiAwarenessContext(new IntPtr(-4));
        if (!inspectOnly && IsIconic(main)) {
            Mark("restore");
            ShowWindowAsync(main,9);
            Thread.Sleep(180);
        }
        var clock=Stopwatch.StartNew();
        bool selected=false, tabChosen=false, foreignRow=false, reopenIfCollapsed=false;
        long rowClickedAt=0, tabClickedAt=0, navigationStarted=-1;
        bool navigationSent=false, escapeSent=false;
        int reveals=0, headerAttempts=0;
        bool sawLibrary=false;
        Node lastAnchor=null, lastTab=null;
        var search=new RailSearch();
        while (clock.ElapsedMilliseconds<11000) {
            Stage="page.read";
            var page=Page.Read(main,lastTab);
            Stage="rail.identify";
            Node tab;
            var rows=page.Sidebar(lastTab,out tab);
            if(tab!=null) lastTab=tab;
            if(tab!=null) { Mark("rail"); sawLibrary=true; }
            if(rows.Length>0) Mark("row");
            if(page.elements.Count==0) Mark("empty");
            var navigation=page.LibraryNavigation();
            if(navigation.Length>0 && tab==null) {
                bool detail=navigation.Any(n=>n.name==CollapseDetails);
                Mark(detail ? "details" : "mini");
                if(inspectOnly) return detail ? "details_ready" : "mini_ready";
                if(navigationStarted<0) {
                    navigationStarted=clock.ElapsedMilliseconds;
                    lastTab=null; lastAnchor=null;
                    Stage="view.reveal";
                    if(detail) RevealDetailsButton(main,navigation.First(n=>n.name==CollapseDetails));
                }
                Stage="view.collapse";
                foreach(var target in navigation) {
                    if(!navigationSent && Click(main,target)) { navigationSent=true; break; }
                }
                long age=clock.ElapsedMilliseconds-navigationStarted;
                if(detail && !escapeSent && age>1100) {
                    escapeSent=true;
                    Stage="view.escape";
                    CloseVerifiedDetails(main);
                }
                if(age>3300) return "library_hidden";
                Thread.Sleep(150);
                IntPtr restored=MainWindow();
                if(restored!=IntPtr.Zero) main=restored;
                continue;
            }
            if(tab!=null) { navigationStarted=-1; navigationSent=false; escapeSent=false; }
            Stage="playlist.identify";
            var play=page.ConfirmedPlay(true);
            if (play!=null) {
                Mark("owner");
                Stage="play.locate";
                IntPtr h; Pt p;
                bool located=Locate(main,play,out h,out p);
                if(inspectOnly) return located ? "ready" : "identified";
                if(!located) {
                    if(headerAttempts++>=3 || !RevealPlaylistHeader(main)) return "covered";
                    Mark("header.reveal");
                    Thread.Sleep(200);
                    continue;
                }
                if(navigateOnly) return "navigated";
                Stage="play.submit";
                if(!MessagePoint(h,ref p,true)) { Mark("bad.point"); return "covered"; }
                return Activate(main,h,p,play) ? "submitted" : "delivery_failed";
            }
            if (inspectOnly) return rows.Length==1 ? "sidebar_ready" : "no_playlist";
            if(selected) {
                if(!tabChosen && clock.ElapsedMilliseconds-rowClickedAt>700 && page.ConfirmedPlay(false)!=null) {
                    // The side rail was showing a collected namesake. Verify
                    // ownership before playback and explicitly choose 自建歌单.
                    foreignRow=true; selected=false;
                } else { Thread.Sleep(180); continue; }
            }
            lastAnchor=page.RailAnchor() ?? lastAnchor;
            if(lastAnchor==null) { Thread.Sleep(200); continue; }
            int visible;
            int signature=page.Signature(tab ?? lastTab ?? lastAnchor,tab!=null,out visible);
            if(tab!=null && !page.SavedSelected() && (tab.state&(2|8|16|512))!=0) tabChosen=true;
            if(rows.Length>1 && !page.SavedSelected()) return "ambiguous";
            if(rows.Length==1 && !foreignRow && !page.SavedSelected()) {
                // The client does not consistently mark its tabs as selected.
                // Try the existing row first; only an editable Miku page can play.
                Stage="rail.select";
                if (Click(main,rows[0])) {
                    Mark("row.open");
                    selected=true; rowClickedAt=clock.ElapsedMilliseconds;
                    Thread.Sleep(200); continue;
                }
                Stage="rail.scroll";
                if (reveals++>=12 || !ScrollSidebar(main,lastAnchor,Toward(main,rows[0]))) return "covered";
            } else if(tab!=null && (!tabChosen || (reopenIfCollapsed && visible==0 &&
                      clock.ElapsedMilliseconds-tabClickedAt>350))) {
                Stage="rail.tab";
                if (Click(main,tab)) {
                    Mark("tab.open");
                    // Some older clients toggle an expanded list closed when
                    // clicking its active tab. Reopen once if its rows vanish.
                    reopenIfCollapsed=!tabChosen && visible>0;
                    tabChosen=true; tabClickedAt=clock.ElapsedMilliseconds;
                    foreignRow=false; search=new RailSearch();
                    Thread.Sleep(200); continue;
                }
                Stage="rail.scroll";
                if(reveals++>=12 || !ScrollSidebar(main,lastAnchor,Toward(main,tab))) return "covered";
            } else {
                Stage="rail.scroll";
                Mark("rail.scroll");
                int direction=search.Next(signature);
                if(direction==0) return "no_playlist";
                if(!ScrollSidebar(main,lastAnchor,direction)) return "covered";
            }
            Thread.Sleep(180);
        }
        return selected ? "no_button" : sawLibrary ? "no_playlist" : "no_library";
    }
}
