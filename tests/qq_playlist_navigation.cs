// Compiled into the same temporary assembly as the real playlist helper.
// No Windows input or player process is used by these fixtures.
public static class PlaylistNavigationChecks
{
    static MikuQQPlaylist.Node Node(string name, int role, int x, int y, params int[] path)
    {
        return new MikuQQPlaylist.Node {name=name,role=role,path=path,
            area=new MikuQQPlaylist.Box{x=x,y=y,right=x+75,bottom=y+30}};
    }
    static void Require(bool value, string message)
    {
        if(!value) throw new System.InvalidOperationException(message);
    }
    public static void Run()
    {
        var page=new MikuQQPlaylist.Page();
        var created=Node("自建歌单",43,25,820,1,0,0,1,0,0,0,0,2,0,0);
        var saved=Node("收藏歌单",43,135,820,1,0,0,1,0,0,0,0,2,0,2);
        var row=Node("Miku",41,96,1130,1,0,0,1,0,0,0,4,2);
        var title=Node("Miku",41,636,118,1,0,0,2,2,1,0,0,0,1,0);
        var play=Node("播放全部",43,637,273,1,0,0,2,2,1,0,0,0,2,0);
        page.elements.AddRange(new[]{created,saved,row,title,play});
        MikuQQPlaylist.Node tab;
        var rows=page.Sidebar(null,out tab);
        Require(rows.Length==1 && rows[0]==row && tab==created,"sidebar row and page heading got confused");
        Require(page.ConfirmedPlay(true)==null,"a collected namesake was accepted");
        saved.state=2;
        Require(page.SavedSelected(),"favorite tab selection was ignored");
        page.elements.Add(Node("编辑",43,1050,110,1,0,0,2,2,1,0,0,0,4,0));
        Require(page.ConfirmedPlay(true)==play,"the editable named playlist was missed");
        row.area.y=119; row.area.bottom=147;
        rows=page.Sidebar(created,out tab);
        Require(rows.Length==1 && rows[0]==row,"the fixed tab header must not mask an off-screen row");
        var details=new MikuQQPlaylist.Page();
        details.elements.Add(Node("收起歌曲详情页",43,22,-65,1,1,0,1));
        details.elements.Add(Node("收起歌曲详情页",43,13,1557,1,1,7,0,0,0));
        Require(details.LibraryNavigation().Length==2 && details.ConfirmedPlay(true)==null,
                "an immersive song panel must open the library before playback");
        page.elements.Remove(created);
        page.elements.Remove(saved);
        row.area.y=190; row.area.bottom=220;
        rows=page.Sidebar(created,out tab);
        Require(tab==null && rows.Length==1 && rows[0]==row,"virtualized tab discarded the visible row");

        var scan=new MikuQQPlaylist.RailSearch();
        Require(scan.Next(10)==-1 && scan.Next(11)==-1,"must scan a changing viewport");
        Require(scan.Next(11)==-1 && scan.Next(11)==1,"must reverse at the bottom");
        Require(scan.Next(9)==1 && scan.Next(9)==1 && scan.Next(9)==0,"must stop at the opposite end");
    }
}
