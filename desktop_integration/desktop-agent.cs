// 桌面界面只负责收发消息、显示曲线；LangChain 和 OPM 的逻辑在 Python 项目中。
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows;
using System.Windows.Controls;
using Microsoft.Win32;

internal sealed partial class Workbench {
 Process textAgentProcess;
 readonly PlotView textAgentPlot=new PlotView();
 readonly List<Tuple<string,string,bool>> textAgentCards=new List<Tuple<string,string,bool>>();
 string textAgentSession=Guid.NewGuid().ToString("N");
 string textAgentFolder="";
 Dictionary<string,object> textAgentResult;
 bool loadingAgentVectors;

 Dictionary<string,object> TextAgentConfig(){
  string path=Path.Combine(root,"text-agent.config.json");
  if(!File.Exists(path))throw new FileNotFoundException("缺少 text-agent.config.json，请先安装文字模拟模块。");
  return Json.Load(path);
 }

 void InitializeTextAgent(){
  Click("NavAgent",delegate{SetPage("AgentPage","agent");});
  Find<ContentControl>("AgentChartHost").Content=textAgentPlot;
  textAgentPlot.PointSelected+=delegate(string value){Text("AgentResultNote",value);};
  Click("AgentExampleButton",delegate{Box("QuestionInput").Text="用默认 SPE1 模拟 90 天，渗透率倍率 1.0，孔隙度 0.3。完成后说明采油井压力和累计产油量。";Box("QuestionInput").Focus();});
  Click("AgentChooseDeckButton",delegate{
   OpenFileDialog dialog=new OpenFileDialog{Filter="OPM 输入文件 (*.DATA)|*.DATA"};
   if(dialog.ShowDialog(Window)==true){Box("QuestionInput").Text="请复制并运行这个已有模型，不修改参数："+dialog.FileName;Box("QuestionInput").Focus();}
  });
  Click("AgentSettingsButton",delegate{SetPage("SettingsPage","agent");});
  Click("AgentNewChatButton",delegate{
   if(IsRunning(textAgentProcess))throw new InvalidOperationException("请等待本轮模拟或回复结束。");
   textAgentSession=Guid.NewGuid().ToString("N");textAgentCards.Clear();RenderTextAgent();
   Status("已新建对话，已有模拟结果与文件仍保留。");
  });
  Click("AgentOpenResultButton",delegate{if(textAgentFolder=="")throw new InvalidOperationException("尚未载入运行结果。");Open(textAgentFolder);});
  Click("AgentOpenCsvButton",delegate{if(textAgentFolder==""||!File.Exists(Path.Combine(textAgentFolder,"summary.csv")))throw new InvalidOperationException("当前没有成功模拟的 CSV。");Open(Path.Combine(textAgentFolder,"summary.csv"));});
  Click("AgentOpenCodeButton",delegate{Open(Json.Get(TextAgentConfig(),"source_root"));});
  Find<ComboBox>("AgentVector").SelectionChanged+=delegate{if(!loadingAgentVectors)RefreshAgentCurve();};
  try{
   string directory=Path.Combine(Json.Get(TextAgentConfig(),"source_root"),"outputs","opm_agent");
   if(Directory.Exists(directory)){
    foreach(string folder in Directory.GetDirectories(directory).OrderByDescending(Directory.GetLastWriteTime)){
     string resultPath=Path.Combine(folder,"result.json");
     if(File.Exists(resultPath)&&Json.Get(Json.Load(resultPath),"status")=="completed"){LoadTextAgentResult(Json.Load(resultPath));break;}
    }
   }
  }catch(Exception error){Log("未载入已有文字模拟结果："+error.ToString());}
 }

 void RenderTextAgent(){
  Find<StackPanel>("AdvisorMessages").Children.Clear();
  Text("AdvisorContext","自然语言模拟 · LangChain + OPM");
  Text("AdvisorState",IsRunning(textAgentProcess)?"正在处理，请等待工具返回。":"输入模拟要求，也可以继续修改上一轮参数。");
  if(textAgentCards.Count==0)AddNotice("你可以说：用 SPE1 模拟 90 天，渗透率倍率为 0.5。首次使用请先在设置中填写 DeepSeek API Key。",false);
  foreach(var card in textAgentCards)AddBubble(card.Item1,card.Item2,card.Item3);
 }

 void AddTextAgentCard(string title,string body,bool response){
  textAgentCards.Add(Tuple.Create(title,body,response));
  if(textAgentCards.Count>180)textAgentCards.RemoveAt(0);
  if(currentKind=="agent")AddBubble(title,body,response);
 }

 void AskTextAgent(string question){
  if(IsRunning(textAgentProcess)||IsRunning(simulation)||IsRunning(advisor))throw new InvalidOperationException("已有后台任务正在运行，请等待结束。");
  string key=Find<PasswordBox>("ApiKey").Password.Trim();
  if(key.Length<10){SetPage("SettingsPage","agent");Box("QuestionInput").Text=question;Text("AdvisorState","在设置中填写 DeepSeek Key，再发送右侧的模拟要求。");return;}
  var configuration=TextAgentConfig();string source=Json.Get(configuration,"source_root"),python=Json.Get(configuration,"python");
  string worker=Path.Combine(source,"desktop_agent_worker.py");
  if(!File.Exists(python)||!File.Exists(worker))throw new FileNotFoundException("文字模拟模块的 Python 或源码路径失效，请检查 text-agent.config.json。");
  string model=Box("ModelName").Text.Trim();if(model=="")throw new InvalidOperationException("请在设置中填写 DeepSeek 模型名。");
  var info=new ProcessStartInfo(python,"-X utf8 "+Quote(worker)+" --model "+Quote(model)){
   WorkingDirectory=source,UseShellExecute=false,CreateNoWindow=true,
   RedirectStandardInput=true,RedirectStandardOutput=true,RedirectStandardError=true,
   StandardOutputEncoding=Encoding.UTF8,StandardErrorEncoding=Encoding.UTF8
  };
  Process process=new Process{StartInfo=info};
  process.OutputDataReceived+=delegate(object sender,DataReceivedEventArgs e){if(e.Data!=null)Window.Dispatcher.BeginInvoke(new Action(delegate{HandleTextAgentEvent(e.Data);}));};
  process.ErrorDataReceived+=delegate(object sender,DataReceivedEventArgs e){if(e.Data!=null)Window.Dispatcher.BeginInvoke(new Action(delegate{Log("Agent 后端："+e.Data);}));};
  AddTextAgentCard("你",question,false);Text("AdvisorState","正在理解要求…");AdvisorButtons(false);
  Find<Button>("AgentNewChatButton").IsEnabled=false;Find<ProgressBar>("TaskProgress").IsIndeterminate=true;
  try{
   process.Start();textAgentProcess=process;processesStarted++;
   process.BeginOutputReadLine();process.BeginErrorReadLine();
   // 密钥不出现在命令行中；直接向标准输入写 UTF-8 JSON。
   byte[] input=Encoding.UTF8.GetBytes(Json.Encode(new Dictionary<string,object>{{"api_key",key},{"question",question},{"session_id",textAgentSession}})+"\n");
   process.StandardInput.BaseStream.Write(input,0,input.Length);process.StandardInput.BaseStream.Flush();process.StandardInput.Close();
   Task.Factory.StartNew(delegate{
    process.WaitForExit();int exit=process.ExitCode;
    Window.Dispatcher.BeginInvoke(new Action(delegate{
     AdvisorButtons(true);Find<Button>("AgentNewChatButton").IsEnabled=true;Find<ProgressBar>("TaskProgress").IsIndeterminate=false;
     Text("AdvisorState",exit==0?"本轮结束，可继续修改参数或提问。":"本轮未完成，请查看上方错误；已有模拟文件保留。");
     Status(exit==0?"文字模拟本轮处理结束。":"文字模拟未完成，已有结果保留。");
    }));
   });
  }catch{AdvisorButtons(true);Find<Button>("AgentNewChatButton").IsEnabled=true;Find<ProgressBar>("TaskProgress").IsIndeterminate=false;throw;}
 }

 void HandleTextAgentEvent(string line){
  try{
   var message=Json.Obj(new JavaScriptSerializer{MaxJsonLength=10000000}.DeserializeObject(line));
   string kind=Json.Get(message,"kind");
   if(kind=="status"){Text("AdvisorState",Json.Get(message,"text"));return;}
   if(kind=="tool_call"){
    string name=Json.Get(message,"name");Text("AdvisorState",name=="execute_simulation"?"OPM 正在求解…":"正在调用工具："+name);
    AddTextAgentCard("工具调用 · "+name,Json.Encode(Json.Value(message,"arguments")),false);return;
   }
   if(kind=="tool_result"){
    var data=Json.Obj(Json.Value(message,"data"));string status=Json.Get(data,"status");
    if(Json.Get(data,"run_id")!=""&&status=="completed"){
     LoadTextAgentResult(data);
     AddTextAgentCard("OPM 模拟完成","运行编号："+Json.Get(data,"run_id")+"\n实际时长："+Json.Get(data,"final_time_days")+" 天\n耗时："+Json.Get(data,"elapsed_seconds")+" 秒\n曲线已显示在左侧。",false);
    }else if(status=="failed")AddTextAgentCard("工具返回错误",Json.Get(data,"error"),false);
    else if(status=="prepared")AddTextAgentCard("输入文件已准备","运行编号："+Json.Get(data,"run_id")+"\n参数："+Json.Encode(Json.Value(data,"parameters")),false);
    else AddTextAgentCard("工具结果 · "+Json.Get(message,"name"),Json.Encode(data),false);
    return;
   }
   if(kind=="assistant"){Text("ApiBadge","DeepSeek 已连接");AddTextAgentCard("DeepSeek",Json.Get(message,"text"),true);return;}
   if(kind=="error"){AddTextAgentCard("本轮未完成",Json.Get(message,"text"),false);return;}
   if(kind=="done")return;
   Log(line);
  }catch(Exception error){Log("无法读取 Agent 事件："+error.Message);}
 }

 void LoadTextAgentResult(Dictionary<string,object> result){
  var artifacts=Json.Obj(Json.Value(result,"artifacts"));string csv=Json.Get(artifacts,"summary.csv");
  if(csv==""||!File.Exists(csv))throw new FileNotFoundException("模拟完成但 CSV 文件不存在。");
  textAgentFolder=Path.GetDirectoryName(csv);textAgentResult=result;
  Text("AgentRunStatus","OPM 已完成");Text("AgentDays",Json.Get(result,"final_time_days")+" 天");Text("AgentSeconds",Json.Get(result,"elapsed_seconds")+" 秒");
  Box("AgentParameters").Text=Json.Encode(Json.Value(result,"parameters"))+"\n\n"+Json.Get(result,"validation_scope");
  loadingAgentVectors=true;var select=Find<ComboBox>("AgentVector");select.Items.Clear();
  foreach(string name in Json.Obj(Json.Value(result,"vectors")).Keys)select.Items.Add(name);
  select.SelectedItem=select.Items.Contains("WOPR:PROD")?"WOPR:PROD":select.Items.Count>0?select.Items[0]:null;
  loadingAgentVectors=false;RefreshAgentCurve();
 }

 void RefreshAgentCurve(){
  if(textAgentResult==null||Find<ComboBox>("AgentVector").SelectedItem==null)return;
  string vector=Convert.ToString(Find<ComboBox>("AgentVector").SelectedItem);
  string[] lines=File.ReadAllLines(Path.Combine(textAgentFolder,"summary.csv"),Encoding.UTF8);
  string[] headers=lines[0].TrimStart('\uFEFF').Split(',');int index=Array.IndexOf(headers,vector);
  if(index<0)return;
  string[][] rows=lines.Skip(1).Where(x=>!String.IsNullOrWhiteSpace(x)).Select(x=>x.Split(',')).ToArray();
  double[] time=rows.Select(x=>Double.Parse(x[0],CultureInfo.InvariantCulture)).ToArray();
  double[] values=rows.Select(x=>Double.Parse(x[index],CultureInfo.InvariantCulture)).ToArray();
  string unit=Json.Get(Json.Obj(Json.Value(Json.Obj(Json.Value(textAgentResult,"vectors")),vector)),"unit");
  textAgentPlot.Data=new PlotData{IsSimulation=true,Unit=vector+"（"+unit+"）",X=time,Observed=values,Best=values,Dates=time.Select(x=>x.ToString("0.##")+" 天").ToArray(),HistoryX=new double[0],HistoryY=new double[0]};
  textAgentPlot.Mode=0;textAgentPlot.InvalidateVisual();
  Text("AgentResultNote","运行编号："+Json.Get(textAgentResult,"run_id")+" · 仅展示真实模拟输出；尚未检验数值收敛和实际油藏适用性。");
 }
}
