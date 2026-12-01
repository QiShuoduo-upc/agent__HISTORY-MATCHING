using System;
using System.Collections;
using System.Collections.Generic;
using System.Data;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;
using Microsoft.Win32;

internal static class Program {
 [STAThread] static int Main(string[] args){
  string root=AppDomain.CurrentDomain.BaseDirectory;bool test=args.Contains("--self-test");
  try{
   Application app=new Application();app.ShutdownMode=ShutdownMode.OnMainWindowClose;
   Workbench workbench=new Workbench(root);app.MainWindow=workbench.Window;
   if(test){workbench.SelfTest();app.Shutdown();return 0;}
   app.Run(workbench.Window);return 0;
  }catch(Exception error){Directory.CreateDirectory(Path.Combine(root,"reports"));File.WriteAllText(Path.Combine(root,"reports","desktop-wpf-error.log"),error.ToString(),Encoding.UTF8);if(!test)MessageBox.Show(error.Message,"历史拟合工作台");return 1;}
 }
}

internal static class Json {
 static readonly JavaScriptSerializer Serializer=new JavaScriptSerializer{MaxJsonLength=100000000};
 public static Dictionary<string,object> Load(string path){return Obj(Serializer.DeserializeObject(File.ReadAllText(path,Encoding.UTF8)));}
 public static void Save(string path,object value){File.WriteAllText(path,Serializer.Serialize(value),new UTF8Encoding(false));}
 public static string Encode(object value){return Serializer.Serialize(value);}
 public static Dictionary<string,object> Obj(object value){return value as Dictionary<string,object>??new Dictionary<string,object>();}
 public static object[] Items(object value){return value is IEnumerable&&!(value is string)?((IEnumerable)value).Cast<object>().ToArray():new object[0];}
 public static object Value(Dictionary<string,object> value,string key){return value.ContainsKey(key)?value[key]:null;}
 public static string Get(Dictionary<string,object> value,string key){return Convert.ToString(Value(value,key),CultureInfo.InvariantCulture)??"";}
 public static double Num(object value){return Convert.ToDouble(value,CultureInfo.InvariantCulture);}
 public static double Number(Dictionary<string,object> value,string key,double fallback){return value.ContainsKey(key)&&value[key]!=null?Num(value[key]):fallback;}
 public static string Hash(string path){using(SHA256 sha=SHA256.Create())using(Stream stream=File.OpenRead(path)){return BitConverter.ToString(sha.ComputeHash(stream)).Replace("-","");}}
}

internal sealed partial class Workbench {
 public readonly Window Window;
 readonly string root;
 readonly Grid shell;
 readonly Dictionary<string,string> outputs=new Dictionary<string,string>();
 readonly Dictionary<string,Dictionary<string,object>> reports=new Dictionary<string,Dictionary<string,object>>();
 readonly PlotView plot=new PlotView(),declinePlot=new PlotView();
 readonly StringBuilder logText=new StringBuilder();
 readonly DispatcherTimer timer=new DispatcherTimer();
 string currentKind="opm",simulationOutput="",configFile,advisorOutput="";
 Dictionary<string,object> config,preview;
 Process simulation,advisor;
 bool loading;
 TextBox logBox;
 int processesStarted;
 FrameworkElement lastReviewAnchor;
 T Find<T>(string name) where T:class {return Window.FindName(name) as T;}
 TextBox Box(string name){return Find<TextBox>(name);}
 void Text(string name,string value){Find<TextBlock>(name).Text=value;}
 void Click(string name,Action action){Find<Button>(name).Click+=delegate{Safe(action);};}

 public Workbench(string root){
  this.root=root;
  using(Stream source=File.OpenRead(Path.Combine(root,"desktop-ui.xaml"))){Window=(Window)XamlReader.Load(source);}
  shell=Find<Grid>("ShellRoot");
  Rect area=SystemParameters.WorkArea;Window.Width=Math.Min(1600,area.Width-32);Window.Height=Math.Min(1000,area.Height-32);Window.MinHeight=Math.Min(680,area.Height-32);Window.MinWidth=Math.Min(1180,area.Width-32);
  Find<ContentControl>("ChartHost").Content=plot;Find<ContentControl>("DeclineChartHost").Content=declinePlot;
  plot.PointSelected+=delegate(string value){Text("ChartDetail",value);};
  configFile=Path.Combine(root,"configs","volve-esmda.json");
  Click("NavFit",delegate{SetPage("FitPage","opm");});Click("NavDecline",delegate{SetPage("DeclinePage","decline");});Click("NavData",delegate{SetPage("DataPage",currentKind);});Click("NavSettings",delegate{SetPage("SettingsPage",currentKind);});
  Click("ChooseConfigButton",ChooseConfig);Click("StartButton",StartSimulation);Click("StopButton",CancelSimulation);
  Click("CheckFlowButton",delegate{StartWorker("check",new List<string>(),"","check");});
  Click("OpenReportButton",delegate{OpenCurrent("report.md");});Click("LoadResultButton",LoadResult);
  Click("ProductionTab",delegate{SetChartMode(0);});Click("ResidualTab",delegate{SetChartMode(1);});Click("EvolutionTab",delegate{SetChartMode(2);});
  Click("ApplyApiButton",ApplyApi);Click("ConnectReviewButton",delegate{ApplyApi();Ask(currentKind=="agent"?"介绍 SPE1 模型支持的模拟参数和单位。":"请评价当前历史拟合，并给出有证据引用的优先检查建议。");});
  Click("EvaluateButton",delegate{Ask(currentKind=="agent"?"介绍 SPE1 模型、可调整的参数和单位。":"请评价当前历史拟合，分别说明训练、留出、物理检查和数据质量。");});
  Click("PriorityButton",delegate{Ask(currentKind=="agent"?"请检查本机 OPM Flow 是否可用。":"当前下一步应优先检查或调整哪个参数、边界？给出原因及证据，明确尚未经过敏感性验证。");});
  Click("SendQuestionButton",delegate{string question=Box("QuestionInput").Text.Trim();if(question.Length==0){Text("AdvisorState","输入问题，或选择上方快捷问题。");return;}Box("QuestionInput").Clear();Ask(question);});
  Click("OpenGuideButton",delegate{Open(Path.Combine(root,"DESKTOP_GUIDE.md"));});
  Click("OpenExcelButton",delegate{Open(Path.Combine(root,"data","volve","Volve production data.xlsx"));});Click("OpenGeologyButton",delegate{Open(Path.Combine(root,"data","volve-model-source"));});Click("LogsButton",ShowLogs);
  Find<ComboBox>("MethodSelect").SelectionChanged+=delegate{if(!loading)UpdateMethod();};
  Box("EnsembleSize").TextChanged+=delegate{if(!loading)UpdateMethod();};Box("AssimilationSteps").TextChanged+=delegate{if(!loading)UpdateMethod();};
  Find<PasswordBox>("ApiKey").PasswordChanged+=delegate{Text("ApiBadge",String.IsNullOrWhiteSpace(Find<PasswordBox>("ApiKey").Password)?"API 未配置":"Key 已填写 · 待请求");};
  foreach(string well in new[]{"15/9-F-14","15/9-F-12","15/9-F-11","15/9-F-1 C","15/9-F-15 D","15/9-F-5"})Find<ComboBox>("DeclineWell").Items.Add(well);
  Find<ComboBox>("DeclineWell").SelectedIndex=0;
  preview=Json.Load(Path.Combine(root,"data","volve","preview.json"));
  Find<DataGrid>("DataGrid").AutoGeneratingColumn+=delegate(object sender,DataGridAutoGeneratingColumnEventArgs e){string name=e.PropertyName;e.Column.Width=new DataGridLength(name=="文件"?420:name=="含义"||name=="内容"?300:name=="井名"||name=="日期"||name=="井下压力 bar"?145:120);e.Column.MinWidth=105;};
  foreach(string view in new[]{"月度完整记录","日度首尾样本","模型文件","字段说明"})Find<ComboBox>("DataView").Items.Add(view);
  Find<ComboBox>("DataWell").Items.Add("全部井筒");foreach(object item in Json.Items(preview["wells"]))Find<ComboBox>("DataWell").Items.Add(Json.Get(Json.Obj(item),"well"));
  Find<ComboBox>("DataView").SelectedIndex=0;Find<ComboBox>("DataWell").SelectedIndex=0;
  Find<ComboBox>("DataView").SelectionChanged+=delegate{RefreshData();};Find<ComboBox>("DataWell").SelectionChanged+=delegate{RefreshData();};RefreshData();
  InitializeTextAgent();ReadConfig();LoadExisting();SetPage("AgentPage","agent");SetChartMode(0);
  timer.Interval=TimeSpan.FromSeconds(1);timer.Tick+=delegate{RefreshProgress();};timer.Start();
  Window.Closing+=delegate(object sender,System.ComponentModel.CancelEventArgs e){if(IsRunning(simulation)||IsRunning(advisor)||IsRunning(textAgentProcess)){e.Cancel=true;Status("后台任务仍在运行。请等待本轮结束。");}};
  Window.SizeChanged+=delegate{Find<ColumnDefinition>("AdvisorColumn").Width=new GridLength(Window.ActualWidth<1320?340:380);};
  Status("在右侧输入模拟要求；历史拟合和评价仍可从左侧导航进入。");
 }
 void Safe(Action action){try{action();}catch(Exception error){Status(error.Message);AddNotice(error.Message,true);}}
 void Status(string value){Text("StatusText",value);}
 void Log(string value){if(logText.Length>35000)logText.Remove(0,15000);logText.AppendLine(value);if(logBox!=null)logBox.Text=logText.ToString();if(value.StartsWith("ES-MDA")||value.StartsWith("已完成第"))Status(value);}
 static bool IsRunning(Process process){return process!=null&&!process.HasExited;}
 void Open(string path){Process.Start(new ProcessStartInfo(path){UseShellExecute=true});}
 void OpenCurrent(string name){if(!outputs.ContainsKey(currentKind))throw new InvalidOperationException("请先载入或生成结果。");Open(Path.Combine(outputs[currentKind],name));}
 void SetPage(string page,string kind){
  foreach(string name in new[]{"AgentPage","FitPage","DeclinePage","DataPage","SettingsPage"})Find<FrameworkElement>(name).Visibility=name==page?Visibility.Visible:Visibility.Collapsed;
  currentKind=kind;
  foreach(string name in new[]{"NavAgent","NavFit","NavDecline","NavData","NavSettings"})Find<Button>(name).Background=Brushes.Transparent;
  string nav=page=="AgentPage"?"NavAgent":page=="FitPage"?"NavFit":page=="DeclinePage"?"NavDecline":page=="DataPage"?"NavData":"NavSettings";
  Find<Button>(nav).Background=Brush("#23495E");
  bool agentMode=kind=="agent";
  foreach(string name in new[]{"LoadResultButton","OpenReportButton","StartButton","StopButton"})Find<Button>(name).Visibility=agentMode?Visibility.Collapsed:Visibility.Visible;
  Find<Button>("StartButton").IsEnabled=!IsRunning(simulation)&&!IsRunning(textAgentProcess)&&(page=="FitPage"||page=="DeclinePage");
  Find<Button>("EvaluateButton").Content=agentMode?"了解 SPE1 模型":"评价当前拟合";
  Find<Button>("PriorityButton").Content=agentMode?"检查 OPM 环境":"优先调整什么？";
  Find<TextBlock>("HeaderSubtitle").Text=agentMode?"文字描述模拟要求 · 准备输入 · OPM 求解 · 查看曲线":"Volve · F-12 单井 / ES-MDA 参数同化与证据评价";
  Box("QuestionInput").ToolTip=agentMode?"例如：用 SPE1 模拟 90 天，渗透率倍率为 0.5。":"输入拟合评价问题。";
  RenderAdvisor();
 }
 static SolidColorBrush Brush(string color){return new SolidColorBrush((Color)ColorConverter.ConvertFromString(color));}
 void SetChartMode(int mode){plot.Mode=mode;plot.InvalidateVisual();string[] names={"ProductionTab","ResidualTab","EvolutionTab"};for(int i=0;i<names.Length;i++){Find<Button>(names[i]).Background=Brush(i==mode?"#E7F4F4":"#FFFFFF");Find<Button>(names[i]).Foreground=Brush(i==mode?"#087F8C":"#61768A");}}
 void ChooseConfig(){OpenFileDialog dialog=new OpenFileDialog{Filter="案例配置 (*.json)|*.json",InitialDirectory=Path.Combine(root,"configs")};if(dialog.ShowDialog(Window)==true){configFile=dialog.FileName;ReadConfig();}}
 void ReadConfig(){
  loading=true;config=Json.Load(configFile);object[] ps=Json.Items(config["parameters"]);if(ps.Length==0)throw new InvalidOperationException("配置中没有参数。");var p=Json.Obj(ps[0]);
  Text("ConfigName",Path.GetFileName(configFile));Find<TextBlock>("ConfigName").ToolTip=configFile;Text("ParameterLabel",Json.Get(p,"name")=="perm_multiplier"?"全局渗透率乘数":Json.Get(p,"name"));
  Box("InitialValue").Text=Json.Get(p,"initial");Box("LowerValue").Text=Json.Get(p,"lower");Box("UpperValue").Text=Json.Get(p,"upper");Box("Budget").Text=Json.Get(config,"max_evaluations")==""?"4":Json.Get(config,"max_evaluations");
  var opts=Json.Obj(Json.Value(config,"optimizer"));Find<ComboBox>("MethodSelect").SelectedIndex=Json.Get(opts,"method")=="esmda"?0:1;
  foreach(var item in new[]{new[]{"EnsembleSize","ensemble_size","20"},new[]{"AssimilationSteps","assimilation_steps","4"},new[]{"PriorStd","prior_logit_std","1"},new[]{"RandomSeed","seed","20261116"}})Box(item[0]).Text=Json.Get(opts,item[1])==""?item[2]:Json.Get(opts,item[1]);
  Box("RelativeStd").Text=(100*Json.Number(opts,"relative_observation_std",.05)).ToString(CultureInfo.InvariantCulture);Box("FloorStd").Text=(100*Json.Number(opts,"observation_std_floor_fraction",.01)).ToString(CultureInfo.InvariantCulture);
  loading=false;UpdateMethod();
 }
 void UpdateMethod(){bool esmda=Find<ComboBox>("MethodSelect").SelectedIndex==0;Find<StackPanel>("EnsembleSettings").Visibility=esmda?Visibility.Visible:Visibility.Collapsed;Find<StackPanel>("BudgetPanel").Visibility=esmda?Visibility.Collapsed:Visibility.Visible;int n,a;if(esmda&&Int32.TryParse(Box("EnsembleSize").Text,out n)&&Int32.TryParse(Box("AssimilationSteps").Text,out a))Text("CallCount","预计 "+(1L+n*((long)a+1))+" 次 OPM 模拟");else Text("CallCount",esmda?"填写有效集合规模和轮数":"按训练 NRMSE 选择参数");}
 double Number(string name){double value;if(!Double.TryParse(Box(name).Text,NumberStyles.Float,CultureInfo.InvariantCulture,out value)||Double.IsNaN(value)||Double.IsInfinity(value))throw new InvalidOperationException("请输入有效数值："+name);return value;}
 int Integer(string name,int minimum){double value=Number(name);if(value<minimum||value>Int32.MaxValue||value!=Math.Floor(value))throw new InvalidOperationException(name+" 必须为不小于 "+minimum+" 的整数。");return (int)value;}
 Dictionary<string,object> RunConfig(){
  var result=Json.Load(configFile);var parameters=Json.Items(result["parameters"]);var p=Json.Obj(parameters[0]);double initial=Number("InitialValue"),lower=Number("LowerValue"),upper=Number("UpperValue");if(lower>=upper||initial<lower||initial>upper)throw new InvalidOperationException("初始值必须位于有效上下界内。");p["initial"]=initial;p["lower"]=lower;p["upper"]=upper;
  string parent=Path.GetDirectoryName(Path.GetFullPath(configFile));foreach(string field in new[]{"case_dir","observations_csv","observation_manifest"})if(result.ContainsKey(field)&&!Path.IsPathRooted(Json.Get(result,field)))result[field]=Path.GetFullPath(Path.Combine(parent,Json.Get(result,field)));
  if(Find<ComboBox>("MethodSelect").SelectedIndex==0){if(parameters.Length!=1||initial<=lower||initial>=upper)throw new InvalidOperationException("ES-MDA 当前使用单参数，初值须严格位于边界之间。");double prior=Number("PriorStd"),relative=Number("RelativeStd")/100,floor=Number("FloorStd")/100;if(Math.Min(prior,Math.Min(relative,floor))<=0)throw new InvalidOperationException("先验和观测误差标准差必须为正。");result["optimizer"]=new Dictionary<string,object>{{"method","esmda"},{"ensemble_size",Integer("EnsembleSize",3)},{"assimilation_steps",Integer("AssimilationSteps",1)},{"seed",Integer("RandomSeed",0)},{"prior_logit_std",prior},{"relative_observation_std",relative},{"observation_std_floor_fraction",floor}};}
  else{result.Remove("optimizer");result["max_evaluations"]=Integer("Budget",2);}return result;
 }
 void StartSimulation(){
  if(IsRunning(simulation)||IsRunning(textAgentProcess))throw new InvalidOperationException("已有模拟任务正在运行。");string id=DateTime.Now.ToString("yyyyMMdd-HHmmss-fff");
  if(currentKind=="decline"){
   string output=Path.Combine(root,"reports","desktop","volve-"+id);var args=new List<string>{"--well",Convert.ToString(Find<ComboBox>("DeclineWell").SelectedItem),"--train",(Number("TrainFraction")/100).ToString(CultureInfo.InvariantCulture),"--out",output};foreach(var field in new[]{new[]{"StartDate","--start"},new[]{"EndDate","--end"}})if(!String.IsNullOrWhiteSpace(Box(field[0]).Text))args.AddRange(new[]{field[1],Box(field[0]).Text.Trim()});StartWorker("volve",args,output,"decline");
  }else{
   var run=RunConfig();Directory.CreateDirectory(Path.Combine(root,"runs"));string saved=Path.Combine(root,"runs","config-"+id+".json");Json.Save(saved,run);string output=Path.Combine(root,"reports","desktop","opm-"+id);StartWorker("opm",new List<string>{"--config",saved,"--out",output},output,"opm");
  }
 }
 static string Quote(string value){return "\""+Regex.Replace(Regex.Replace(value,"(\\\\*)\"","$1$1\\\""),"(\\\\+)$","$1$1")+"\"";}
 Process Launch(string mode,IEnumerable<string> args,string input,Action<string> onLine,Action<int> done){
  string python=Json.Get(Json.Load(Path.Combine(root,"app-runtime.local.json")),"python");if(!File.Exists(python))throw new FileNotFoundException("Python 路径失效，请更新 app-runtime.local.json。");
  var argv=new List<string>{"-X","utf8",Path.Combine(root,"desktop_worker.py"),mode};argv.AddRange(args);
  var info=new ProcessStartInfo(python,String.Join(" ",argv.Select(Quote))){WorkingDirectory=root,UseShellExecute=false,CreateNoWindow=true,RedirectStandardInput=true,RedirectStandardOutput=true,RedirectStandardError=true,StandardOutputEncoding=Encoding.UTF8,StandardErrorEncoding=Encoding.UTF8};
  Process process=new Process{StartInfo=info};process.OutputDataReceived+=delegate(object sender,DataReceivedEventArgs e){if(e.Data!=null)Window.Dispatcher.BeginInvoke(new Action(delegate{onLine(e.Data);}));};process.ErrorDataReceived+=delegate(object sender,DataReceivedEventArgs e){if(e.Data!=null)Window.Dispatcher.BeginInvoke(new Action(delegate{onLine(e.Data);}));};
  process.Start();processesStarted++;process.BeginOutputReadLine();process.BeginErrorReadLine();if(input!=null)process.StandardInput.WriteLine(input);process.StandardInput.Close();
  Task.Factory.StartNew(delegate{process.WaitForExit();int exit=process.ExitCode;Window.Dispatcher.BeginInvoke(new Action(delegate{Safe(delegate{done(exit);});}));});return process;
 }
 void StartWorker(string mode,List<string> args,string output,string kind){
  if(IsRunning(simulation))throw new InvalidOperationException("已有任务运行中。");simulationOutput=output;Find<Button>("StartButton").IsEnabled=false;Find<Button>("StopButton").IsEnabled=mode=="opm";Find<Button>("CheckFlowButton").IsEnabled=false;Status("后台任务运行中；当前图表仍为已载入的结果。");
  try{simulation=Launch(mode,args,null,Log,delegate(int exit){Find<Button>("StartButton").IsEnabled=true;Find<Button>("CheckFlowButton").IsEnabled=true;Find<Button>("StopButton").IsEnabled=false;Find<ProgressBar>("TaskProgress").IsIndeterminate=false;
   if(mode!="check"&&File.Exists(Path.Combine(output,"result.json"))){LoadReport(kind,output);if(exit==0&&Find<CheckBox>("AutoReview").IsChecked==true&&!String.IsNullOrWhiteSpace(Find<PasswordBox>("ApiKey").Password)&&!IsRunning(advisor))Ask("请评价刚完成的历史拟合，并给出有证据引用的调参和边界检查优先级。");}
   Status(exit==0?"任务完成；评价和建议见右侧。":"任务未完成，详见运行日志；已有结果仍保留。");
  });}catch{Find<Button>("StartButton").IsEnabled=true;Find<Button>("CheckFlowButton").IsEnabled=true;Find<Button>("StopButton").IsEnabled=false;throw;}
 }
 void CancelSimulation(){if(!IsRunning(simulation))return;if(!String.IsNullOrWhiteSpace(simulationOutput)&&Directory.Exists(simulationOutput)){File.WriteAllText(Path.Combine(simulationOutput,"cancel.flag"),"user stop");Find<Button>("StopButton").IsEnabled=false;Status("当前 OPM 结束后停止后续试算。");}}
 void RefreshProgress(){if(!IsRunning(simulation)||String.IsNullOrEmpty(simulationOutput))return;string file=Path.Combine(simulationOutput,"run_status.json");if(!File.Exists(file))return;try{var state=Json.Load(file);var bar=Find<ProgressBar>("TaskProgress");bar.Maximum=Json.Number(state,"expected_flow_runs",101);bar.Value=Json.Number(state,"successful_runs",0);Status("真实模拟 "+bar.Value+" / "+bar.Maximum+" · 集合阶段 "+Json.Get(state,"stage")+" · 已完成更新 "+Json.Get(state,"completed_assimilations")+" 轮");}catch(IOException){}catch(ArgumentException){}}
 void LoadExisting(){
  var candidates=new List<string>();foreach(string name in new[]{"desktop","volve-esmda"}){string directory=Path.Combine(root,"reports",name);if(Directory.Exists(directory))candidates.AddRange(Directory.GetDirectories(directory));}
  string chosen=null;foreach(string folder in candidates.OrderByDescending(Directory.GetLastWriteTime)){string path=Path.Combine(folder,"result.json");if(!File.Exists(path))continue;var r=Json.Load(path);if(Json.Get(r,"case_id")=="volve-f12-bhp-controlled"&&Json.Get(r,"optimizer_method")=="esmda"&&Json.Get(r,"status")=="completed"){chosen=folder;break;}}
  if(chosen==null)chosen=Path.Combine(root,"reports","volve-opm","run-002");if(File.Exists(Path.Combine(chosen,"result.json")))LoadReport("opm",chosen);
  string baseline=Path.Combine(root,"reports","volve","first-run");if(File.Exists(Path.Combine(baseline,"result.json")))LoadReport("decline",baseline);
 }
 void LoadResult(){OpenFileDialog dialog=new OpenFileDialog{Filter="拟合结果 (result.json)|result.json",InitialDirectory=Path.Combine(root,"reports")};if(dialog.ShowDialog(Window)==true){var r=Json.Load(dialog.FileName);string kind=Json.Get(r,"workflow")=="opm_actual_closed_loop"?"opm":"decline";LoadReport(kind,Path.GetDirectoryName(dialog.FileName));SetPage(kind=="opm"?"FitPage":"DeclinePage",kind);}}
 public static Dictionary<string,object> Metric(Dictionary<string,object> report,string phase){
  if(Json.Get(report,"workflow")=="opm_actual_closed_loop"){
   var evaluation=report.ContainsKey("before_after_evaluation")?Json.Obj(Json.Value(Json.Obj(report["before_after_evaluation"]),"after")):Json.Obj(Json.Value(report,"image_evaluation"));var vectors=Json.Obj(Json.Value(evaluation,phase));return vectors.Count>0?Json.Obj(vectors.Values.First()):new Dictionary<string,object>();
  }
  var fit=Json.Items(Json.Value(report,"candidates")).Select(Json.Obj).FirstOrDefault(x=>Json.Get(x,"model")==Json.Get(report,"chosen_model"));return fit==null?new Dictionary<string,object>():Json.Obj(Json.Value(Json.Obj(Json.Value(fit,"metrics")),phase));
 }
 static string Verdict(string value){return value=="pass"?"通过":value=="fail"?"未通过":value=="reject"?"存在检查失败":value=="review"?"需要复核":"证据待补充";}
 static string Format(Dictionary<string,object> value,string name,bool percent){return value.ContainsKey(name)&&value[name]!=null?(Json.Num(value[name])*(percent?100:1)).ToString(percent?"0.00":"0.0000",CultureInfo.InvariantCulture)+(percent?"%":""):"—";}
 void LoadReport(string kind,string folder){
  var report=Json.Load(Path.Combine(folder,"result.json"));if(Json.Get(report,"status")!=""&&Json.Get(report,"status")!="completed")throw new InvalidOperationException("所选任务尚未完成。");outputs[kind]=folder;reports[kind]=report;
  if(kind=="opm"){
   plot.Data=PlotData.FromOpm(report);plot.InvalidateVisual();var train=Metric(report,"train");var validation=Metric(report,"validation");Text("TrainMetric",Format(train,"Eas_normalized",false));Text("TrainState",Verdict(Json.Get(train,"image_verdict")));Text("ValidationMetric",Format(validation,"Erav",true));Text("ValidationState",Verdict(Json.Get(validation,"image_verdict"))+" · 条件验证");Text("RunMetric",Json.Get(report,"successful_runs"));string method=Json.Get(report,"optimizer_method")=="esmda"?"ES-MDA":"Brent";Text("ResultMethod",method+" · 已保存结果");Text("ResultContext","当前图表："+method+" 已保存结果。左侧为下一次运行配置，载入不会自动试算。");
   DataTable table=new DataTable();foreach(string name in new[]{"数据段","平均相对误差","归一化RMSE","正最大误差","负最大误差","规则"})table.Columns.Add(name);foreach(string phase in new[]{"train","validation"}){var m=Metric(report,phase);table.Rows.Add(phase=="train"?"训练":"留出",Format(m,"Erav",true),Format(m,"Eas_normalized",false),Format(m,"Epmax",true),Format(m,"Enmax",true),Verdict(Json.Get(m,"image_verdict")));}Find<DataGrid>("MetricsGrid").ItemsSource=table.DefaultView;
  }else{declinePlot.Data=PlotData.FromDecline(report,folder);declinePlot.InvalidateVisual();Text("DeclineSummary","已载入井："+Json.Get(report,"well")+"\n统计模型："+Json.Get(report,"chosen_model")+"\n训练 "+Json.Get(report,"train_count")+" 月 / 留出 "+Json.Get(report,"validation_count")+" 月\n训练："+Verdict(Json.Get(Metric(report,"train"),"image_verdict"))+"\n留出："+Verdict(Json.Get(Metric(report,"validation"),"image_verdict")));}
  if(kind==currentKind)RenderAdvisor();
 }
 void RefreshData(){
  int view=Find<ComboBox>("DataView").SelectedIndex;if(view<0||preview==null)return;
  string[] headers=view==0?new[]{"月份","井名","开井 h","油 Sm³","气 Sm³","水 Sm³","注气 Sm³","注水 Sm³","原表行号"}:view==1?new[]{"日期","井名","类型","开井 h","油 Sm³","水 Sm³","注水 Sm³","井下压力 bar","原表行号"}:view==2?new[]{"文件","内容","字节数"}:new[]{"字段","含义","单位或类型"};
  DataTable table=new DataTable();foreach(string header in headers)table.Columns.Add(header);string field=new[]{"monthly","daily_samples","model_files","dictionary"}[view];Find<ComboBox>("DataWell").IsEnabled=view<2;
  foreach(object item in Json.Items(preview[field])){var row=Json.Items(item);if(view<2&&Find<ComboBox>("DataWell").SelectedIndex>0&&Convert.ToString(row[1])!=Convert.ToString(Find<ComboBox>("DataWell").SelectedItem))continue;table.Rows.Add(row.Take(headers.Length).Select(x=>x==null?"缺失":Convert.ToString(x,CultureInfo.InvariantCulture)).ToArray());}
  Find<DataGrid>("DataGrid").ItemsSource=table.DefaultView;Text("DataNote","显示 "+table.Rows.Count+" 条 · "+(view==1?"日表为首尾样本，完整记录请打开原始Excel。":"原始数据保持不变；浏览筛选不改变拟合案例。"));
 }
 void ApplyApi(){bool hasKey=Find<PasswordBox>("ApiKey").Password.Trim().Length>=10;Text("ApiBadge",hasKey?"Key 已配置 · 尚未验证":"API 未配置");Text("AdvisorState",hasKey?"可评价当前结果或输入问题。":"请在设置中输入有效的 DeepSeek API Key。");}
 void Ask(string question){
  if(currentKind=="agent"){AskTextAgent(question);return;}
  if(IsRunning(advisor)){Text("AdvisorState","DeepSeek 正在评价，请等待本次回复。");return;}if(!outputs.ContainsKey(currentKind)){AddNotice("请先载入一份已完成的拟合结果。",false);return;}
  string key=Find<PasswordBox>("ApiKey").Password.Trim();if(key.Length<10){SetPage("SettingsPage",currentKind);Text("AdvisorState","先填写 API Key，再点击“评价当前结果”。");return;}
  string model=Box("ModelName").Text.Trim();if(model.Length==0)throw new InvalidOperationException("请输入 DeepSeek 模型名。");
  advisorOutput=outputs[currentKind];string target=advisorOutput;Text("AdvisorState","DeepSeek 正在分析当前结果与参数范围…");AdvisorButtons(false);AddBubble("你",question,false);
  string input=Json.Encode(new Dictionary<string,object>{{"api_key",key},{"question",question}});
  try{advisor=Launch("advisor",new[]{"--out",target,"--model",model},input,Log,delegate(int exit){AdvisorButtons(true);if(exit==0){Text("ApiBadge","DeepSeek 评价已连接");if(outputs.ContainsKey(currentKind)&&outputs[currentKind]==target){RenderAdvisor();Text("AdvisorState","评价完成 · 调参顺序为未经敏感性验证的定性建议。");}else Text("AdvisorState","另一份报告的评价已完成，已保存在对应结果中。");}else{Text("AdvisorState","请求未完成，详见运行日志。已有本地结果保留。");AddNotice("DeepSeek 请求未完成，请检查密钥、余额、模型名或网络。",true);}});}catch{AdvisorButtons(true);throw;}
 }
 void AdvisorButtons(bool enabled){foreach(string name in new[]{"EvaluateButton","PriorityButton","SendQuestionButton","ConnectReviewButton"})Find<Button>(name).IsEnabled=enabled;}
 TextBlock Paragraph(string text,double size,string color){return new TextBlock{Text=text,FontSize=size,Foreground=Brush(color),TextWrapping=TextWrapping.Wrap,LineHeight=size*1.65};}
 StackPanel Card(string title,string label,bool teal){var panel=new StackPanel();panel.Children.Add(new TextBlock{Text=title,FontSize=12,FontWeight=FontWeights.SemiBold,Foreground=Brush(teal?"#087F8C":"#6F8094"),Margin=new Thickness(0,0,0,8)});var border=new Border{Background=Brush(teal?"#F0F8F8":"#F3F6FA"),Padding=new Thickness(13),CornerRadius=new CornerRadius(9),Margin=new Thickness(0,0,0,13),Child=panel};Find<StackPanel>("AdvisorMessages").Children.Add(border);return panel;}
 void AddBubble(string title,string body,bool teal){var panel=Card(title,"",teal);panel.Children.Add(Paragraph(body,14,"#293D51"));Find<ScrollViewer>("AdvisorScroll").ScrollToEnd();}
 void AddNotice(string text,bool error){var panel=Card(error?"操作提示":"说明","",false);panel.Children.Add(Paragraph(text,13,error?"#AD473E":"#60738A"));}
 void RenderAdvisor(){
  if(currentKind=="agent"){RenderTextAgent();return;}
  Find<StackPanel>("AdvisorMessages").Children.Clear();if(!reports.ContainsKey(currentKind)){AddNotice("请先运行或载入历史拟合结果。",false);return;}
  var r=reports[currentKind];string label=currentKind=="opm"?(Json.Get(r,"case_id")=="volve-f12-bhp-controlled"?"Volve F-12":Json.Get(r,"case_id"))+" · 已保存模拟结果":Json.Get(r,"well")+" · 递减基线";Text("AdvisorContext",label);
  var t=Metric(r,"train");var v=Metric(r,"validation");var local=Card("本地规则摘要 · 非 DeepSeek 回复","",false);
  local.Children.Add(Paragraph("训练："+Verdict(Json.Get(t,"image_verdict"))+"，NRMSE "+Format(t,"Eas_normalized",false)+"。\n留出："+Verdict(Json.Get(v,"image_verdict"))+"，平均相对误差 "+Format(v,"Erav",true)+"。",14,"#2B4156"));
  local.Children.Add(Paragraph(currentKind=="opm"?"当前只启用全局渗透率乘数；压力参考深度与动态饱和度仍有证据缺口。":"统计递减模型未独立验证油藏物质守恒。",12,"#718298"));
  string cache=Path.Combine(outputs[currentKind],"advisor.json");
  try{if(File.Exists(cache)){
   var envelope=Json.Load(cache);if(Json.Get(envelope,"status")=="validated"&&Json.Get(envelope,"report_sha256").Equals(Json.Hash(Path.Combine(outputs[currentKind],"result.json")),StringComparison.OrdinalIgnoreCase)){
    object[] turns=Json.Items(Json.Value(envelope,"turns"));foreach(object item in turns.Skip(Math.Max(0,turns.Length-3))){var turn=Json.Obj(item);AddBubble("你",Json.Get(turn,"question"),false);RenderReview(Json.Obj(turn["review"]),Json.Obj(envelope["parameter_context"]),Json.Get(envelope,"model"));}Text("AdvisorState","已载入对应当前结果的 DeepSeek 评价，可继续追问。");Window.Dispatcher.BeginInvoke(DispatcherPriority.Loaded,new Action(delegate{if(lastReviewAnchor!=null)lastReviewAnchor.BringIntoView();}));return;
   }
  }}catch(Exception){AddNotice("已保存的侧栏评价缓存不可读，可重新请求；原始拟合结果未改变。",false);}
  if(Json.Get(r,"llm_status")=="validated"&&r.ContainsKey("llm_review"))RenderReview(Json.Obj(r["llm_review"]),new Dictionary<string,object>(),"已保存评价");
  else{AddNotice("DeepSeek 将在这里解释拟合偏差、指标冲突和缺失证据，并给出调参或边界检查的优先建议。",false);Text("AdvisorState","配置 API Key 后点击评价；无需重新运行 OPM。");}
 }
 void RenderReview(Dictionary<string,object> review,Dictionary<string,object> context,string model){
  var panel=Card("DeepSeek · "+model,"",true);lastReviewAnchor=panel;panel.Children.Add(Paragraph(Json.Get(review,"summary"),14,"#203C4D"));
  var evidence=new StackPanel();foreach(object item in Json.Items(Json.Value(review,"findings"))){var row=Json.Obj(item);evidence.Children.Add(Paragraph("• "+Json.Get(row,"text"),13,"#344D60"));evidence.Children.Add(Paragraph("依据："+String.Join(" · ",Json.Items(Json.Value(row,"evidence_ids")).Select(Convert.ToString)),11,"#81909E"));}
  panel.Children.Add(new Expander{Header="展开评价依据与证据引用",Content=evidence,FontSize=12,Margin=new Thickness(0,10,0,0)});
  var candidates=Json.Items(Json.Value(context,"candidates")).Select(Json.Obj).ToDictionary(x=>Json.Get(x,"id"));
  foreach(var row in Json.Items(Json.Value(review,"parameter_recommendations")).Select(Json.Obj).OrderBy(x=>Json.Num(x["priority"]))){
   string id=Json.Get(row,"parameter_id");var p=candidates.ContainsKey(id)?candidates[id]:new Dictionary<string,object>();
   var advice=Card("建议 "+Json.Get(row,"priority")+" · "+(Json.Get(p,"label")==""?id:Json.Get(p,"label")),"",true);
   advice.Children.Add(Paragraph("定性优先级 · 尚未经过敏感性验证",11,"#9D7239"));advice.Children.Add(Paragraph(Json.Get(row,"rationale"),13,"#334B5E"));advice.Children.Add(Paragraph("下一步："+Json.Get(row,"suggested_action"),13,"#334B5E"));
   if(p.ContainsKey("available_in_app")&&!Convert.ToBoolean(p["available_in_app"]))advice.Children.Add(Paragraph("当前未接入自动调参，需人工核查或另加试算。",11,"#83909D"));
   advice.Children.Add(Paragraph("依据："+String.Join(" · ",Json.Items(Json.Value(row,"evidence_ids")).Select(Convert.ToString)),11,"#81909E"));
  }
 }
 void ShowLogs(){Window popup=new Window{Title="运行日志",Width=850,Height=550,Owner=Window};logBox=new TextBox{Text=logText.ToString(),IsReadOnly=true,AcceptsReturn=true,VerticalScrollBarVisibility=ScrollBarVisibility.Auto,FontFamily=new FontFamily("Consolas"),FontSize=13,TextWrapping=TextWrapping.Wrap};popup.Content=logBox;popup.Closed+=delegate{logBox=null;};popup.Show();}
 void Render(double width,double height,double scale,string path){shell.Measure(new Size(width,height));shell.Arrange(new Rect(0,0,width,height));shell.UpdateLayout();var bitmap=new RenderTargetBitmap((int)(width*scale),(int)(height*scale),96*scale,96*scale,PixelFormats.Pbgra32);bitmap.Render(shell);var encoder=new PngBitmapEncoder();encoder.Frames.Add(BitmapFrame.Create(bitmap));using(Stream file=File.Create(path))encoder.Save(file);}
 public void SelfTest(){
  Directory.CreateDirectory(Path.Combine(root,"reports","ui-v2"));if(Find<ComboBox>("MethodSelect").SelectedIndex!=0||RunConfig()["optimizer"]==null||plot.Data==null||plot.Data.Observed.Length!=32)throw new InvalidOperationException("WPF defaults or saved OPM result failed.");
  if(((DataView)Find<DataGrid>("DataGrid").ItemsSource).Count!=526)throw new InvalidOperationException("WPF full monthly data failed.");
  if(Find<Button>("NavAgent")==null||textAgentPlot.Data==null||!textAgentPlot.Data.IsSimulation)throw new InvalidOperationException("文字模拟入口或真实 OPM 曲线未载入。"+logText.ToString());
  SetPage("AgentPage","agent");Render(1600,960,1,Path.Combine(root,"reports","ui-v2","agent-page.png"));Render(1280,800,1,Path.Combine(root,"reports","ui-v2","agent-page-1280.png"));SetPage("FitPage","opm");
  Render(1600,960,1,Path.Combine(root,"reports","ui-v2","workbench-100.png"));Render(1600,960,1.5,Path.Combine(root,"reports","ui-v2","workbench-150.png"));Render(1600,960,2,Path.Combine(root,"reports","ui-v2","workbench-200.png"));Render(1280,800,1,Path.Combine(root,"reports","ui-v2","workbench-1280.png"));
  SetPage("SettingsPage","opm");Render(1600,960,1,Path.Combine(root,"reports","ui-v2","settings.png"));SetPage("DataPage","opm");Render(1600,960,1,Path.Combine(root,"reports","ui-v2","data.png"));SetPage("FitPage","opm");
  var fixture=Json.Obj(new JavaScriptSerializer().DeserializeObject("{\"summary\":\"界面测试内容（非真实 DeepSeek 回复）：训练误差仍需改进；建议先核实压力边界，再验证渗透率参数。\",\"findings\":[{\"text\":\"保留训练未通过与留出条件验证的区别。\",\"evidence_ids\":[\"F.train\",\"F.validation\"]}],\"parameter_recommendations\":[{\"parameter_id\":\"bhp_reference_depth\",\"priority\":1,\"rationale\":\"压力测点与模型参考深度尚未核实，可能影响参数解释。\",\"suggested_action\":\"先核对测点和深度，再安排独立扰动；尚未经过敏感性验证。\",\"evidence_ids\":[\"A.parameters\",\"P.missing\"]}]}"));
  var context=Json.Obj(new JavaScriptSerializer().DeserializeObject("{\"candidates\":[{\"id\":\"bhp_reference_depth\",\"label\":\"井下压力参考深度\",\"available_in_app\":false}]}"));
  RenderReview(fixture,context,"界面测试 · 非真实回复");Render(1600,960,1,Path.Combine(root,"reports","ui-v2","advisor-layout-test.png"));
  Json.Save(Path.Combine(root,"reports","desktop-wpf-selftest.json"),new{passed=true,technology="WPF vector UI",text_agent=true,text_agent_plot_loaded=true,side_advisor=true,monthly_rows=526,plot_points=plot.Data.Observed.Length,backend_processes_started=processesStarted,live_api_called=false,full_simulation_started=false,renders=9,sidebar_fixture_labelled=true});timer.Stop();
 }
}
