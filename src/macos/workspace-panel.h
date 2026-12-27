#import "workspace-attachments.h"
#import "workspace-copy.h"
// Imported after rootPath. AppKit owns the pasteboard; no SPICE fallback.
static NSString *BaseFile(NSString *name) {
    return [rootPath.stringByDeletingLastPathComponent stringByAppendingPathComponent:name];
}
static BOOL IntegrationsLocked(void) {
    struct stat st;
    return !lstat(BaseFile(@"emergency.lock").fileSystemRepresentation,&st) || errno!=ENOENT;
}
static NSData *IntegrationEpoch(void) {
    return [NSData dataWithContentsOfFile:BaseFile(@"generation.json")] ?: [NSData data];
}
static BOOL ClipAllows(NSString *mode, NSString *direction) {
    return ([@[@"in",@"out"] containsObject:direction] &&
            ([mode isEqual:direction] || [mode isEqual:@"both"]));
}
static BOOL ClipSafe(NSString *kind, NSData *data, BOOL duplex) {
    if(!data.length || data.length>4*1024*1024)return NO;
    if([kind isEqual:@"png"])return data.length>=8 && !memcmp(data.bytes,"\x89PNG\r\n\x1a\n",8);
    if(![kind isEqual:@"text"] || memchr(data.bytes,0,data.length))return NO;
    NSString *text=[[NSString alloc]initWithData:data encoding:NSUTF8StringEncoding];
    if(duplex)return text!=nil;
    // Keep the previous policy only when paired with an older Guest.
    NSString *pattern=@"(?i)(-----BEGIN [^\\n]{0,40}PRIVATE KEY|"
        @"(authorization|cookie|password|passwd|api[_-]?key|token|secret)\\s*[\"']?\\s*[:=]|bearer\\s+\\S+|"
        @"(sk-|gh[pousr]_|github_pat_|xox[baprs]-)[\\w-]{8,}|(AKIA|ASIA)[A-Z0-9]{16}|"
        @"eyJ[\\w-]+\\.[\\w-]+\\.[\\w-]+|://[^/\\s]+:[^/\\s]+@)";
    return text && [text rangeOfString:pattern options:NSRegularExpressionSearch].location==NSNotFound;
}
static NSDictionary *RunPanel(NSArray *args) {
    NSTask *task=[NSTask new];
    task.executableURL=[NSURL fileURLWithPath:@"/usr/bin/python3"];
    task.arguments=[@[@"-IB",[rootPath stringByAppendingPathComponent:@"dashboard.py"]] arrayByAddingObjectsFromArray:args];
    NSPipe *pipe=[NSPipe pipe];task.standardOutput=pipe;
    task.standardInput=task.standardError=NSFileHandle.fileHandleWithNullDevice;
    if(![task launchAndReturnError:NULL])return nil;
    NSData *data=[pipe.fileHandleForReading readDataToEndOfFile];[task waitUntilExit];
    id reply=data.length?[NSJSONSerialization JSONObjectWithData:data options:0 error:NULL]:nil;
    return [reply isKindOfClass:NSDictionary.class]?reply:nil;
}
static void AuditEvent(NSString *op, NSString *result, NSString *reason) {
    static dispatch_queue_t queue;
    static dispatch_once_t once;
    dispatch_once(&once,^{queue=dispatch_queue_create("org.workspacevm.audit",DISPATCH_QUEUE_SERIAL);});
    dispatch_async(queue,^{@autoreleasepool{RunPanel(@[@"event",op,result,reason]);}});
}
static NSArray *PolicyStamp(void) {
    struct stat s;
    for(NSString *name in @[@"grants.json",@"permissions.json"]){
        if(lstat(BaseFile(name).fileSystemRepresentation,&s) || !S_ISREG(s.st_mode) ||
           s.st_uid!=getuid() || (s.st_mode&077) || s.st_nlink!=1 || s.st_size>65536)return nil;
    }
    NSData *raw=[NSData dataWithContentsOfFile:BaseFile(@"grants.json")];
    id grants=raw?[NSJSONSerialization JSONObjectWithData:raw options:0 error:NULL]:nil;
    if(![grants isKindOfClass:NSDictionary.class] || !grants[@"clipboard"])return nil;
    return @[@(s.st_ino).stringValue,@(s.st_ctimespec.tv_sec*1000000000LL+s.st_ctimespec.tv_nsec).stringValue,
             grants[@"clipboard"]];
}

@interface WorkspacePanel : NSObject
@property(strong) NSPanel *panel;
@property(strong) NSTextView *report;
@property(strong) NSTextField *status;
@property(strong) NSButton *unlock;
@property(weak) NSWindow *guestWindow;
@property NSUInteger messageNumber;
@property(strong) NSPipe *tx;
@property(strong) NSPipe *rx;
@property(copy) NSString *mode;
@property(copy) NSString *session;
@property(copy) NSArray *stamp;
@property NSInteger change;
@property NSTimeInterval readyUntil;
@property NSTimeInterval handshakeUntil;
@property(copy) NSData *epoch;
@property NSTimeInterval nextPing;
@property BOOL writing;
@property BOOL attachments;
@property BOOL fileCopy;
@property(strong) WorkspaceFileCopy *incoming;
@property(strong) NSMutableArray<WorkspaceStagedFiles*> *staged;
@property(strong) dispatch_queue_t fileQueue;
@property(strong) WorkspacePaste *paste;
- (void)tick;
- (void)finishPaste:(BOOL)success;
@property NSUInteger sequence;
@property(strong) dispatch_queue_t actions;
@end

@implementation WorkspacePanel
- (instancetype)init {
    if((self=[super init])){
        _tx=[NSPipe pipe];_rx=[NSPipe pipe];_mode=@"off";
        _actions=dispatch_queue_create("org.workspacevm.panel",DISPATCH_QUEUE_SERIAL);
        _staged=[NSMutableArray array];
        _fileQueue=dispatch_queue_create("org.workspacevm.clipboard.files",DISPATCH_QUEUE_SERIAL);
        int fd=_tx.fileHandleForWriting.fileDescriptor;
        fcntl(fd,F_SETFL,fcntl(fd,F_GETFL)|O_NONBLOCK);
    }
    return self;
}
- (BOOL)valid {
    return !IntegrationsLocked() && [self.epoch isEqual:IntegrationEpoch()] && [self.stamp isEqual:PolicyStamp()];
}
- (NSString*)activeMode {
    return self.readyUntil>NSProcessInfo.processInfo.systemUptime && self.valid?self.mode:@"off";
}
- (void)transmit:(NSDictionary*)message {
    if(self.writing)return;
    self.writing=YES;
    NSString *ticket=self.session;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY,0),^{@autoreleasepool{
        NSMutableData *frame=[[NSJSONSerialization dataWithJSONObject:message options:0 error:NULL]mutableCopy];
        [frame appendBytes:"\n" length:1];
        int fd=self.tx.fileHandleForWriting.fileDescriptor;
        NSUInteger offset=0;
        double until=NSProcessInfo.processInfo.systemUptime+3;
        while(offset<frame.length && NSProcessInfo.processInfo.systemUptime<until){
            if(![self.session isEqual:ticket] || !self.valid)break;
            struct pollfd p={fd,POLLOUT,0};
            if(poll(&p,1,100)<=0)continue;
            ssize_t count=write(fd,(const char*)frame.bytes+offset,MIN(4096,frame.length-offset));
            if(count>0)offset+=count;
            else if(errno!=EAGAIN && errno!=EINTR)break;
        }
        if(offset && offset<frame.length)write(fd,"\n",1);
        if(message[@"data"] && !message[@"paste"])AuditEvent(@"send",offset==frame.length?@"ok":@"failed",offset==frame.length?@"none":@"cancelled");
        dispatch_async(dispatch_get_main_queue(),^{
            self.writing=NO;
            if(self.incoming && !self.incoming.requested)[self tick];
            if(!self.paste)return;
            if([message[@"paste"]isEqual:self.paste.identifier] && offset!=frame.length)
                [self finishPaste:NO];
            else [self tick];
        });
    }});
}
- (void)finishPaste:(BOOL)success {
    WorkspacePaste *paste=self.paste;
    if(!paste)return;
    self.paste=nil;
    BOOL ok=success && paste.sent && paste.current() && [self.session isEqual:paste.ticket] &&
        ClipAllows(self.activeMode,@"out") && NSProcessInfo.processInfo.systemUptime<paste.deadline;
    AuditEvent(@"send",ok?@"ok":@"failed",ok?@"none":@"cancelled");
    paste.completion(ok);
}
- (void)disable {
    self.incoming=nil;self.fileCopy=NO;
    self.attachments=NO;
    [self finishPaste:NO];
    BOOL connected=self.session!=nil;
    self.mode=@"off";self.session=nil;self.stamp=nil;self.epoch=nil;self.readyUntil=0;self.handshakeUntil=0;
    if(connected && !self.writing){
        NSData *message=[[NSString stringWithFormat:@"{\"v\":2,\"id\":\"%@\",\"mode\":\"off\"}\n",
                          NSUUID.UUID.UUIDString]dataUsingEncoding:NSUTF8StringEncoding];
        write(self.tx.fileHandleForWriting.fileDescriptor,message.bytes,message.length);
    }
}
- (BOOL)expired {
    double now=NSProcessInfo.processInfo.systemUptime;
    return (self.readyUntil>0 && self.readyUntil<=now) || (self.handshakeUntil>0 && self.handshakeUntil<=now);
}
- (void)handshake {
    // Keep only the operator's current in-memory grant. Never reuse old data or acknowledgements.
    self.incoming=nil;self.fileCopy=NO;self.attachments=NO;
    self.readyUntil=0;
    self.session=NSUUID.UUID.UUIDString;
    self.handshakeUntil=NSProcessInfo.processInfo.systemUptime+5;
    self.nextPing=0;
    [self finishPaste:NO];
}
- (NSPasteboard*)board {return NSPasteboard.generalPasteboard;}
- (NSInteger)clipboardRevision {return self.board.changeCount;}
- (BOOL)currentCopy:(WorkspaceFileCopy*)job {
    return self.fileCopy && self.incoming==job && [self.activeMode isEqual:@"both"] &&
        [job.ticket isEqual:self.session] && !self.paste && job.revision==self.clipboardRevision &&
        NSProcessInfo.processInfo.systemUptime<job.deadline;
}
- (void)requestFileCopy:(BOOL (^)(void))trigger {
    self.incoming=nil;
    if(!self.fileCopy || ![self.activeMode isEqual:@"both"]){
        trigger();
        return;
    }
    WorkspaceFileCopy *job=[WorkspaceFileCopy new];
    job.identifier=NSUUID.UUID.UUIDString;job.ticket=self.session;
    job.revision=self.clipboardRevision;
    job.deadline=NSProcessInfo.processInfo.systemUptime+3;
    job.sendCopyKey=trigger;
    self.incoming=job;
    [self tick];
}
- (void)fileMessage:(NSString*)message {
    self.status.stringValue=message;
    NSWindow *window=self.guestWindow;
    if(!window)return;
    NSUInteger number=++self.messageNumber;
    window.subtitle=message;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW,4*NSEC_PER_SEC),dispatch_get_main_queue(),^{
        if(self.messageNumber==number && [window.subtitle isEqual:message])window.subtitle=@"";
    });
}
- (void)fileResult:(BOOL)ok {
    self.incoming=nil;
    [self fileMessage:ok?@"文件已复制，可在 Mac 按 ⌘V 粘贴":@"文件未复制，请检查类型、数量和大小"];
    AuditEvent(@"receive",ok?@"ok":@"failed",ok?@"none":@"invalid");
}
- (void)receiveFile:(NSDictionary*)msg {
    WorkspaceFileCopy *job=self.incoming;
    if(!job || ![job.identifier isEqual:msg[@"copy"]])return;
    if(![self currentCopy:job]){self.incoming=nil;return;}
    if(![job accept:msg]){[self fileResult:NO];return;}
    if([msg[@"step"]isEqual:@"begin"])[self fileMessage:@"正在复制文件到 Mac…"];
    if(!job.complete)return;
    NSUInteger bytes=job.size;
    for(WorkspaceStagedFiles *files in self.staged)bytes+=files.size;
    if(self.staged.count>=12 || bytes>128*1024*1024){[self fileResult:NO];return;}
    dispatch_async(self.fileQueue,^{@autoreleasepool{
        WorkspaceStagedFiles *files=[job stage];
        dispatch_async(dispatch_get_main_queue(),^{
            if(self.incoming!=job)return;
            if(![self currentCopy:job]){self.incoming=nil;return;}
            if(!files){[self fileResult:NO];return;}
            NSPasteboard *board=self.board;
            if(board.changeCount!=job.revision){self.incoming=nil;return;}
            NSInteger owned=[board prepareForNewContentsWithOptions:NSPasteboardContentsCurrentHostOnly];
            BOOL ok=board.changeCount==owned && [board writeObjects:files.urls];
            if(ok){
                self.change=board.changeCount;
                [self.staged addObject:files];
            }
            [self fileResult:ok];
        });
    }});
}
- (void)tick {
    double now=NSProcessInfo.processInfo.systemUptime;
    while(self.staged.count && self.staged.firstObject.expires<=now)[self.staged removeObjectAtIndex:0];
    if([self.mode isEqual:@"off"])return;
    if(!self.valid){[self disable];self.status.stringValue=@"授权已变化，剪贴板关闭";return;}
    if(self.expired){
        [self handshake];
        self.status.stringValue=@"正在重连剪贴板，传输已暂停";
    }
    if(self.paste && (!self.paste.current() || !self.attachments ||
       ![self.paste.ticket isEqual:self.session] || !ClipAllows(self.activeMode,@"out") ||
       NSProcessInfo.processInfo.systemUptime>=self.paste.deadline))[self finishPaste:NO];
    if(self.incoming && ![self currentCopy:self.incoming]){
        if(self.incoming.items)[self fileMessage:@"复制已中断，Mac 剪贴板未更新"];
        self.incoming=nil;
    }
    if(self.writing)return;
    if([self.mode isEqual:@"in"] && self.readyUntil>0)self.change=self.clipboardRevision;
    if(self.nextPing<=now){
        self.nextPing=now+2;
        [self transmit:@{@"v":@2,@"mode":self.mode,@"id":self.session,@"fileCopy":@1}];
        return;
    }
    if(self.incoming && !self.incoming.requested){
        self.incoming.requested=YES;
        [self transmit:@{@"v":@2,@"id":self.session,@"copy":self.incoming.identifier,@"step":@"arm"}];
        return;
    }
    if(self.incoming)return;
    if(self.paste){
        NSDictionary *frame=[self.paste nextFrame];
        if(frame)[self transmit:frame];
        return;
    }
    if(!ClipAllows(self.activeMode,@"out"))return;
    NSPasteboard *board=self.board;
    if(board.changeCount==self.change)return;
    self.change=board.changeCount;
    if([board.types containsObject:NSPasteboardTypeFileURL])return;
    if(PrivatePasteboard(board)){
        AuditEvent(@"send",@"denied",@"sensitive");return;
    }
    BOOL image=HasImage(board);
    NSString *kind=image?@"png":@"text";
    NSData *data=image?ClipboardPNG(board):[[board stringForType:NSPasteboardTypeString]dataUsingEncoding:NSUTF8StringEncoding];
    if(!data || board.changeCount!=self.change)return;
    if(!ClipSafe(kind,data,self.fileCopy)){
        AuditEvent(@"send",@"denied",@"invalid");self.status.stringValue=@"自动共享未完成，请检查格式和大小";return;
    }
    if(ClipAllows(self.activeMode,@"out"))
        [self transmit:@{@"v":@2,@"id":self.session,@"kind":kind,@"data":[data base64EncodedStringWithOptions:0]}];
}
- (void)receive:(NSDictionary*)msg {
    if(![msg isKindOfClass:NSDictionary.class] || ![msg[@"v"] isEqual:@2] ||
       ![self.session isEqual:msg[@"id"]] || !self.valid)return;
    if(self.expired){[self tick];return;}
    if(msg[@"copy"]){[self receiveFile:msg];return;}
    if(msg[@"paste"]){
        if([msg[@"paste"]isEqual:self.paste.identifier] && (self.paste.sent || [msg[@"staged"]isEqual:@NO]))
            [self finishPaste:[msg[@"staged"]isEqual:@YES]];
        return;
    }
    if([msg[@"ready"]isEqual:@YES]){
        self.attachments=[msg[@"attachments"]isEqual:@1];
        self.fileCopy=[self.mode isEqual:@"both"] && FileInteger(msg[@"fileCopy"],1) &&
                      [msg[@"fileCopy"]isEqual:@1];
        if(!self.fileCopy)self.incoming=nil;
        if(!self.readyUntil){
            // Changes while disconnected are never replayed as automatic clipboard traffic.
            self.change=self.clipboardRevision;
            self.handshakeUntil=0;
            self.status.stringValue=self.fileCopy && self.attachments?@"剪贴板已连接 · 文件可双向复制":@"剪贴板已连接 · 请检查组件版本";
        }
        self.readyUntil=NSProcessInfo.processInfo.systemUptime+5;return;
    }
    if(self.paste)return;
    self.incoming=nil;
    if(!ClipAllows(self.activeMode,@"in")){AuditEvent(@"receive",@"denied",@"policy");return;}
    NSString *kind=msg[@"kind"],*encoded=msg[@"data"];
    NSData *data=[encoded isKindOfClass:NSString.class]?[[NSData alloc]initWithBase64EncodedString:encoded options:0]:nil;
    if(!ClipSafe(kind,data,self.fileCopy)){
        AuditEvent(@"receive",@"denied",@"invalid");self.status.stringValue=@"自动共享未完成，请检查格式和大小";return;
    }
    NSPasteboard *board=self.board;
    if(board.changeCount!=self.change){
        if(!ClipAllows(self.mode,@"out"))self.change=board.changeCount;
        AuditEvent(@"receive",@"denied",@"stale");return;
    }
    NSPasteboardItem *item=[NSPasteboardItem new];
    if(![item setData:data forType:[kind isEqual:@"text"]?NSPasteboardTypeString:NSPasteboardTypePNG])return;
    [board clearContents];
    BOOL ok=[board writeObjects:@[item]];self.change=board.changeCount;
    AuditEvent(@"receive",ok?@"ok":@"failed",ok?@"none":@"unavailable");
}
- (void)start {
    NSMutableData *buffer=[NSMutableData data];
    __weak WorkspacePanel *weakPanel=self;
    self.rx.fileHandleForReading.readabilityHandler=^(NSFileHandle *handle){
        NSData *chunk=handle.availableData;
        if(!chunk.length){handle.readabilityHandler=nil;return;}
        [buffer appendData:chunk];
        if(buffer.length>6*1024*1024){[buffer setLength:0];return;}
        for(;;){
            const char *nl=memchr(buffer.bytes,'\n',buffer.length);
            if(!nl)return;
            NSUInteger n=nl-(const char*)buffer.bytes;
            NSData *line=[buffer subdataWithRange:NSMakeRange(0,n)];
            [buffer replaceBytesInRange:NSMakeRange(0,n+1) withBytes:NULL length:0];
            id msg=[NSJSONSerialization JSONObjectWithData:line options:0 error:NULL];
            if(msg)dispatch_sync(dispatch_get_main_queue(),^{[weakPanel receive:msg];});
        }
    };
    NSTimer *heartbeat=[NSTimer timerWithTimeInterval:.35 repeats:YES block:^(__unused NSTimer *timer){[weakPanel tick];}];
    [NSRunLoop.mainRunLoop addTimer:heartbeat forMode:NSRunLoopCommonModes];
}
- (void)run:(NSArray*)args {
    NSString *action=args.firstObject;
    if([action isEqual:@"clipboard"])[self disable];
    NSUInteger seq=++self.sequence;
    self.status.stringValue=@"处理中…";
    NSData *epoch=IntegrationEpoch();
    dispatch_async(self.actions,^{
        if(![epoch isEqual:IntegrationEpoch()])return;
        NSDictionary *reply=RunPanel(args);
        dispatch_async(dispatch_get_main_queue(),^{
            if(seq!=self.sequence)return;
            BOOL success=[reply[@"ok"]isEqual:@YES];
            self.unlock.hidden=!IntegrationsLocked();
            self.report.string=reply[@"text"]?:@"无法执行，请检查本机组件";
            [self.report scrollRangeToVisible:NSMakeRange(0,0)];
            self.status.stringValue=success?@"已完成":@"未完成";
            if(success && [action isEqual:@"clipboard"] && ![args.lastObject isEqual:@"off"]){
                self.epoch=epoch;
                self.stamp=reply[@"stamp"];
                if(!self.valid){[self disable];self.status.stringValue=@"授权已失效";return;}
                self.mode=args.lastObject;[self handshake];
                self.status.stringValue=@"等待剪贴板 v2 握手";
            }
            if(success && reply[@"confirm"]){
                NSAlert *alert=[NSAlert new];alert.messageText=@"删除这些 Guest 安装包？";
                alert.informativeText=[self.report.string stringByAppendingString:@"\n仅清理预览清单。删除不可撤销。"];
                [alert addButtonWithTitle:@"取消"];[alert addButtonWithTitle:@"确认清理"];
                [alert beginSheetModalForWindow:self.panel completionHandler:^(NSModalResponse response){
                    if(response==NSAlertSecondButtonReturn && seq==self.sequence)[self run:@[@"cleanup",reply[@"confirm"]]];
                }];
            }
        });
    });
}
- (void)choose:(NSButton*)sender {
    [self run:[sender.identifier componentsSeparatedByString:@" "]];
}
- (void)preparePanel {
    if(!self.panel){
        self.panel=[[NSPanel alloc]initWithContentRect:NSMakeRect(0,0,710,568)
            styleMask:NSWindowStyleMaskTitled|NSWindowStyleMaskClosable backing:NSBackingStoreBuffered defer:NO];
        self.panel.title=@"Claude 工作环境  ·  健康与宿主机权限";
        self.panel.releasedWhenClosed=NO;[self.panel center];
        NSView *view=self.panel.contentView;
        NSArray *rows=@[
            @[@"环境检查",@"刷新概览|health",@"网络自检|network",@"沙箱自检|sandbox",@"工具链|tools",@"审计|audit"],
            @[@"宿主机权限",@"开启 SSH|ssh on",@"关闭 SSH|ssh off",@"开启构建|build on",@"关闭构建|build off",@"校验配置|policy"],
            @[@"剪贴板",@"开启双向共享|clipboard both",@"关闭共享|clipboard off"],
            @[@"Guest 磁盘",@"分类占用|disk",@"预览清理…|packages"],
            @[@"Claude 模板",@"预览内容|preview",@"安装模板|install",@"撤销安装|undo"]];
        CGFloat y=520;
        for(NSArray *row in rows){
            NSTextField *title=[NSTextField labelWithString:row[0]];title.frame=NSMakeRect(22,y+5,100,20);
            title.font=[NSFont boldSystemFontOfSize:13];[view addSubview:title];
            CGFloat x=127;
            for(NSUInteger i=1;i<row.count;i++){
                NSArray *pair=[row[i] componentsSeparatedByString:@"|"];
                NSButton *button=[NSButton buttonWithTitle:pair[0] target:self action:@selector(choose:)];
                button.identifier=pair[1];[button sizeToFit];
                [button setFrameOrigin:NSMakePoint(x,y)];x+=button.frame.size.width+3;[view addSubview:button];
            }
            y-=36;
        }
        self.unlock=[NSButton buttonWithTitle:@"解除旧版锁定" target:self action:@selector(choose:)];
        self.unlock.identifier=@"restore";self.unlock.hidden=YES;
        [self.unlock sizeToFit];[self.unlock setFrameOrigin:NSMakePoint(555,520)];
        [view addSubview:self.unlock];
        NSTextField *note=[NSTextField labelWithString:@"复制文件用 ⌘C，切到另一端按 ⌘V 粘贴。"];
        note.textColor=NSColor.secondaryLabelColor;note.frame=NSMakeRect(22,344,342,20);[view addSubview:note];
        self.status=[NSTextField labelWithString:@""];self.status.frame=NSMakeRect(368,344,317,20);
        self.status.alignment=NSTextAlignmentRight;[view addSubview:self.status];
        NSScrollView *scroll=[[NSScrollView alloc]initWithFrame:NSMakeRect(22,22,666,314)];
        scroll.hasVerticalScroller=YES;scroll.borderType=NSBezelBorder;
        self.report=[[NSTextView alloc]initWithFrame:scroll.contentView.bounds];self.report.editable=NO;
        self.report.textContainerInset=NSMakeSize(12,10);self.report.font=[NSFont systemFontOfSize:14];
        self.report.verticallyResizable=YES;self.report.autoresizingMask=NSViewWidthSizable;
        scroll.documentView=self.report;[view addSubview:scroll];
    }
}
- (void)show:(id)sender {
    [self preparePanel];
    self.unlock.hidden=!IntegrationsLocked();
    [self.panel makeKeyAndOrderFront:nil];[self run:@[@"health"]];
}
@end
