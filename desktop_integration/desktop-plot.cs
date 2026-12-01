using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Windows;
using System.Windows.Input;
using System.Windows.Media;

internal sealed class PlotData {
 public double[] X,Observed,Initial,Best,Low,High,HistoryX,HistoryY;
 public string[] Dates;
 public int ValidationStart=-1;
 public bool IsDecline;
 public bool IsSimulation;
 public string Unit="当日产油体积（Sm³）";
 static double[] Numbers(object value){return Json.Items(value).Select(Json.Num).ToArray();}
 public static PlotData FromOpm(Dictionary<string,object> report){
  var observations=Json.Items(report["observations"]).Select(Json.Obj).ToArray();
  var history=Json.Items(report["history"]).Select(Json.Obj).Where(x=>Json.Get(x,"status")=="completed").ToArray();
  var best=history.First(x=>Json.Num(x["iteration"])==Json.Num(report["best_iteration"]));
  PlotData data=new PlotData{X=observations.Select(x=>Json.Num(x["time_days"])).ToArray(),Observed=observations.Select(x=>Json.Num(x["value"])).ToArray(),Dates=observations.Select(x=>Json.Get(x,"date")).ToArray(),Initial=Numbers(history[0]["predicted"]),Best=Numbers(best["predicted"]),ValidationStart=Array.FindIndex(observations,x=>Json.Get(x,"phase")=="validation"),HistoryX=history.Select(x=>Json.Num(x["iteration"])).ToArray(),HistoryY=history.Select(x=>Json.Num(x["objective"])).ToArray()};
  if(report.ContainsKey("ensemble")){
   var stages=Json.Items(Json.Obj(report["ensemble"])["stages"]);var final=Json.Obj(stages[stages.Length-1]);var values=Json.Items(final["predicted"]).Select(Numbers).ToArray();data.Low=new double[data.X.Length];data.High=new double[data.X.Length];
   for(int i=0;i<data.X.Length;i++){double[] column=values.Select(x=>x[i]).OrderBy(x=>x).ToArray();data.Low[i]=Quantile(column,.1);data.High[i]=Quantile(column,.9);}
  }return data;
 }
 static double Quantile(double[] values,double p){double index=(values.Length-1)*p;int lower=(int)Math.Floor(index),upper=(int)Math.Ceiling(index);return values[lower]+(values[upper]-values[lower])*(index-lower);}
 public static PlotData FromDecline(Dictionary<string,object> report,string folder){
  var rows=File.ReadAllLines(Path.Combine(folder,"matched_series.csv")).Skip(1).Where(x=>!String.IsNullOrWhiteSpace(x)).Select(x=>x.Split(',')).ToArray();
  DateTime first=DateTime.Parse(rows[0][0],CultureInfo.InvariantCulture);return new PlotData{IsDecline=true,Unit="开井日产量（Sm³/开井日）",Dates=rows.Select(x=>x[0]).ToArray(),X=rows.Select(x=>(DateTime.Parse(x[0],CultureInfo.InvariantCulture)-first).TotalDays).ToArray(),Observed=rows.Select(x=>Double.Parse(x[3],CultureInfo.InvariantCulture)).ToArray(),Best=rows.Select(x=>Double.Parse(x[4],CultureInfo.InvariantCulture)).ToArray(),ValidationStart=Array.FindIndex(rows,x=>x[2]=="validation"),HistoryX=new double[0],HistoryY=new double[0]};
 }
}

internal sealed class PlotView:FrameworkElement {
 public PlotData Data;
 public int Mode;
 public event Action<string> PointSelected;
 int selected=-1;
 Rect plotRect;
 double scaleMin,scaleMax;
 static readonly Brush Ink=ColorBrush("#637A90"),GridBrush=ColorBrush("#EAF0F5"),Teal=ColorBrush("#087F8C"),Navy=ColorBrush("#223E56"),Orange=ColorBrush("#D9954F");
 static Brush ColorBrush(string value){return new SolidColorBrush((Color)ColorConverter.ConvertFromString(value));}
 public PlotView(){SnapsToDevicePixels=true;UseLayoutRounding=true;ClipToBounds=true;MouseMove+=Move;MouseLeave+=delegate{selected=-1;InvalidateVisual();};}
 void Text(DrawingContext dc,string text,double x,double y,double size,Brush color){var formatted=new FormattedText(text,CultureInfo.GetCultureInfo("zh-CN"),FlowDirection.LeftToRight,new Typeface("Microsoft YaHei UI"),size,color,VisualTreeHelper.GetDpi(this).PixelsPerDip);dc.DrawText(formatted,new Point(x,y));}
 double LabelWidth(string value,double size){return new FormattedText(value,CultureInfo.GetCultureInfo("zh-CN"),FlowDirection.LeftToRight,new Typeface("Microsoft YaHei UI"),size,Ink,VisualTreeHelper.GetDpi(this).PixelsPerDip).Width;}
 double[] CurrentX(){return Mode==2&&Data.HistoryX!=null?Data.HistoryX:Data.X;}
 void Move(object sender,MouseEventArgs e){if(Data==null)return;double[] x=CurrentX();if(x.Length==0||plotRect.Width<1)return;double value=scaleMin+(e.GetPosition(this).X-plotRect.Left)/plotRect.Width*(scaleMax-scaleMin);selected=Enumerable.Range(0,x.Length).OrderBy(i=>Math.Abs(x[i]-value)).First();string detail;
  if(Mode==2)detail="试算 "+x[selected].ToString("0")+" · 训练 NRMSE "+Data.HistoryY[selected].ToString("0.0000");
  else if(Data.IsSimulation)detail=Data.Dates[selected]+" · "+Data.Unit+" = "+Data.Best[selected].ToString("0.####");
  else detail=Data.Dates[selected]+" · 实测 "+Data.Observed[selected].ToString("0.00")+" · 模拟 "+Data.Best[selected].ToString("0.00")+" · "+(Data.Observed[selected]>0?"相对偏差 "+((Data.Best[selected]-Data.Observed[selected])/Data.Observed[selected]*100).ToString("+0.0;-0.0;0")+"%":"相对误差未知")+" · "+(Data.ValidationStart>=0&&selected>=Data.ValidationStart?"留出":"训练");
  ToolTip=detail;if(PointSelected!=null)PointSelected(detail);InvalidateVisual();
 }
 protected override void OnRender(DrawingContext dc){
  base.OnRender(dc);dc.DrawRectangle(Brushes.White,null,new Rect(0,0,ActualWidth,ActualHeight));
  if(Data==null||ActualWidth<130||ActualHeight<130){Text(dc,"载入结果后显示矢量曲线",20,45,14,Ink);return;}
  double[] x=CurrentX();if(x.Length==0){Text(dc,"此统计模型没有 OPM 试算记录",20,45,14,Ink);return;}
  double[] primary=Mode==2?Data.HistoryY:Mode==1?Data.Best.Select((v,i)=>Data.Observed[i]>0?(v-Data.Observed[i])/Data.Observed[i]*100:Double.NaN).ToArray():Data.Best;
  var all=primary.Where(IsFinite).ToList();if(Mode==0){all.AddRange(Data.Observed);if(Data.Initial!=null)all.AddRange(Data.Initial);if(Data.High!=null)all.AddRange(Data.High);}if(all.Count==0)return;
  double min=Mode==1?Math.Min(-15,all.Min()):0,max=Math.Max(Mode==1?15:0.01,all.Max());double step=Nice((max-min)/4);min=Math.Floor(min/step)*step;max=Math.Ceiling(max/step)*step;if(max<=min)max=min+step;
  Text(dc,Mode==2?"训练归一化 RMSE":Mode==1?"相对偏差（%）":Data.Unit,4,0,12,Ink);
  double legendX=5,legendY=27;
  if(Mode==0){if(!Data.IsSimulation)Legend(dc,"实测",Navy,ref legendX,ref legendY);if(Data.Initial!=null)Legend(dc,"初始模拟",Orange,ref legendX,ref legendY);Legend(dc,Data.IsSimulation?"OPM 模拟":Data.IsDecline?"递减拟合":"代表模型",Teal,ref legendX,ref legendY);if(Data.Low!=null)Legend(dc,"集合 P10–P90",ColorBrush("#8FCBC6"),ref legendX,ref legendY);}
  else Legend(dc,Mode==1?"代表模型偏差":"各次真实模拟",Teal,ref legendX,ref legendY);
  plotRect=new Rect(63,legendY+28,Math.Max(20,ActualWidth-80),Math.Max(30,ActualHeight-legendY-78));
  double xMin=x[0],xMax=x[x.Length-1];if(xMax==xMin)xMax=xMin+1;double padding=(xMax-xMin)*.015;xMin-=padding;xMax+=padding;scaleMin=xMin;scaleMax=xMax;
  Func<double,double> px=v=>plotRect.Left+(v-xMin)/(xMax-xMin)*plotRect.Width;
  Func<double,double> py=v=>plotRect.Bottom-(v-min)/(max-min)*plotRect.Height;
  for(double value=min;value<=max+step*.01;value+=step){double yy=py(value);dc.DrawLine(new Pen(GridBrush,1),new Point(plotRect.Left,yy),new Point(plotRect.Right,yy));string label=Math.Abs(value)<.0000001?"0":value.ToString(step<.1?"0.000":step<1?"0.00":"0.#",CultureInfo.InvariantCulture);Text(dc,label,plotRect.Left-LabelWidth(label,11)-9,yy-8,11,Ink);}
  foreach(int index in Enumerable.Range(0,5).Select(i=>(int)Math.Round((x.Length-1)*i/4.0)).Distinct()){double xx=px(x[index]);string label=Mode==2?x[index].ToString("0"):DateLabel(Data.Dates[index],Data.IsDecline);double width=LabelWidth(label,11);Text(dc,label,Math.Max(2,Math.Min(ActualWidth-width-2,xx-width/2)),plotRect.Bottom+10,11,Ink);}
  dc.PushClip(new RectangleGeometry(plotRect));
  if(Mode!=2&&Data.ValidationStart>=0){double start=Data.ValidationStart==0?xMin:(x[Data.ValidationStart-1]+x[Data.ValidationStart])/2;dc.DrawRectangle(ColorBrush("#F0EAF8"),null,new Rect(px(start),plotRect.Top,plotRect.Right-px(start),plotRect.Height));Text(dc,"留出段",Math.Min(plotRect.Right-47,px(start)+7),plotRect.Top+7,11,ColorBrush("#8872A2"));}
  if(Mode==0&&Data.Low!=null){var geometry=new StreamGeometry();using(var g=geometry.Open()){g.BeginFigure(new Point(px(x[0]),py(Data.Low[0])),true,true);for(int i=1;i<x.Length;i++)g.LineTo(new Point(px(x[i]),py(Data.Low[i])),true,false);for(int i=x.Length-1;i>=0;i--)g.LineTo(new Point(px(x[i]),py(Data.High[i])),true,false);}geometry.Freeze();dc.DrawGeometry(ColorBrush("#CCE8E4"),null,geometry);}
  if(Mode==0&&Data.Initial!=null)Line(dc,x,Data.Initial,px,py,new Pen(Orange,1.7){DashStyle=DashStyles.Dash});
  if(Mode==1){foreach(double threshold in new[]{-10.0,10.0})dc.DrawLine(new Pen(ColorBrush("#D8A39D"),1){DashStyle=DashStyles.Dash},new Point(plotRect.Left,py(threshold)),new Point(plotRect.Right,py(threshold)));}
  Line(dc,x,primary,px,py,new Pen(Teal,2.3));
  if(Mode==0&&!Data.IsSimulation)for(int i=0;i<x.Length;i++)dc.DrawEllipse(Navy,new Pen(Brushes.White,1),new Point(px(x[i]),py(Data.Observed[i])),3.6,3.6);
  if(Mode==2)for(int i=0;i<x.Length;i++)dc.DrawEllipse(Teal,null,new Point(px(x[i]),py(primary[i])),3.3,3.3);
  if(selected>=0&&selected<x.Length&&IsFinite(primary[selected])){double xx=px(x[selected]);dc.DrawLine(new Pen(ColorBrush("#A5BBCB"),1){DashStyle=DashStyles.Dot},new Point(xx,plotRect.Top),new Point(xx,plotRect.Bottom));dc.DrawEllipse(Brushes.White,new Pen(Teal,2),new Point(xx,py(primary[selected])),4.5,4.5);}
  dc.Pop();
  dc.DrawLine(new Pen(ColorBrush("#C8D5E0"),1),new Point(plotRect.Left,plotRect.Bottom),new Point(plotRect.Right,plotRect.Bottom));
 }
 static bool IsFinite(double value){return !Double.IsNaN(value)&&!Double.IsInfinity(value);}
 static double Nice(double value){double power=Math.Pow(10,Math.Floor(Math.Log10(Math.Max(value,1e-12))));double fraction=value/power;return (fraction<=1?1:fraction<=2?2:fraction<=5?5:10)*power;}
 static string DateLabel(string raw,bool longTerm){DateTime value;return DateTime.TryParse(raw,CultureInfo.InvariantCulture,DateTimeStyles.None,out value)?value.ToString(longTerm?"yyyy-MM":"MM-dd"):raw;}
 void Legend(DrawingContext dc,string label,Brush color,ref double x,ref double y){double width=LabelWidth(label,11)+32;if(x+width>ActualWidth-5&&x>5){x=5;y+=24;}dc.DrawLine(new Pen(color,2.6),new Point(x,y+7),new Point(x+17,y+7));Text(dc,label,x+23,y-2,11,Ink);x+=width+12;}
 static void Line(DrawingContext dc,double[] x,double[] y,Func<double,double> px,Func<double,double> py,Pen pen){for(int i=1;i<x.Length;i++)if(IsFinite(y[i-1])&&IsFinite(y[i]))dc.DrawLine(pen,new Point(px(x[i-1]),py(y[i-1])),new Point(px(x[i]),py(y[i])));}
}
