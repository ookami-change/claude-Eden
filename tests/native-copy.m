// Exercise the real macOS file pasteboard with a private name and synthetic data.
#define main WorkspaceApplicationMain
#import "../src/macos/main.m"
#undef main
#include <assert.h>

@interface CopyFixture : WorkspacePanel
@property(strong) NSPasteboard *sample;
@property(copy) NSDictionary *request;
@property BOOL validGrant;
@property NSInteger result;
@end
@implementation CopyFixture
- (BOOL)valid {return self.validGrant;}
- (NSPasteboard*)board {return self.sample;}
- (void)transmit:(NSDictionary*)msg {self.request=msg;}
- (void)fileResult:(BOOL)ok {self.result=ok?1:-1;self.incoming=nil;}
@end

static NSDictionary *Frame(CopyFixture *panel, NSDictionary *body) {
    NSMutableDictionary *msg=[body mutableCopy];
    msg[@"id"]=panel.request[@"id"];
    msg[@"copy"]=panel.request[@"copy"];
    msg[@"v"]=@2;
    return msg;
}

static void Arm(CopyFixture *panel) {
    panel.result=0;
    panel.request=nil;
    __block int pressed=0;
    [panel requestFileCopy:^BOOL{pressed++;return YES;}];
    assert(!pressed && [panel.request[@"step"]isEqual:@"arm"]);
    [panel receive:@{@"v":@2,@"id":panel.session,@"copy":@"stale",@"step":@"armed"}];
    assert(!pressed);
    [panel receive:Frame(panel,@{@"step":@"armed"})];
    assert(pressed==1 && !panel.result);
}

static void Drain(CopyFixture *panel) {
    dispatch_sync(panel.fileQueue,^{});
    [NSRunLoop.currentRunLoop runUntilDate:[NSDate dateWithTimeIntervalSinceNow:.08]];
}

static NSArray *Sample(void) {
    NSData *data=[@"hello" dataUsingEncoding:NSUTF8StringEncoding];
    return @[
        @{@"step":@"begin",@"sha256":AttachmentDigest(data),@"items":@[
            @{@"name":@"文 #.txt",@"size":@5},@{@"name":@"文 #.txt",@"size":@0}]},
        @{@"step":@"chunk",@"offset":@0,@"data":[data base64EncodedStringWithOptions:0]},
        @{@"step":@"end"}
    ];
}

int main(int argc,const char **argv) {
    @autoreleasepool {
        NSPasteboard *board=[NSPasteboard pasteboardWithUniqueName];
        assert([board setString:@"original" forType:NSPasteboardTypeString]);
        CopyFixture *panel=[CopyFixture new];
        panel.validGrant=YES;panel.sample=board;panel.session=NSUUID.UUID.UUIDString;
        panel.mode=@"both";panel.nextPing=NSProcessInfo.processInfo.systemUptime+60;
        NSDictionary *ack=@{@"v":@2,@"id":panel.session,@"ready":@YES,@"attachments":@1};
        [panel receive:ack];
        __block int legacy=0;
        [panel requestFileCopy:^BOOL{legacy++;return YES;}];
        assert(legacy==1 && !panel.incoming && !panel.request);
        [panel receive:@{@"v":@2,@"id":panel.session,@"ready":@YES,@"attachments":@1,@"fileCopy":@1}];
        NSData *sample=[@"token=example" dataUsingEncoding:NSUTF8StringEncoding];
        assert(panel.fileCopy && ClipSafe(@"text",sample,YES) && !ClipSafe(@"text",sample,NO));
        for(id name in @[@"../bad",@".hidden",@"a/b",@"x:y",@"x\\y",@"x\n",@1,NSNull.null])
            assert(!FileBasename(name));
        for(id number in @[@YES,@(-1),@1.5,@201,@"1",NSNull.null])assert(!FileInteger(number,200));
        NSArray *frames=Sample();
        NSInteger original=board.changeCount;
        Arm(panel);
        [panel receive:Frame(panel,frames[1])];
        assert(panel.result==-1 && !panel.incoming);
        Arm(panel);
        [panel receive:Frame(panel,frames[0])];
        [panel receive:Frame(panel,@{@"step":@"chunk",@"data":@"d29ybGQ=",@"offset":@0})];
        [panel receive:Frame(panel,frames[2])];
        Drain(panel);
        assert(panel.result==-1 && !panel.staged.count && board.changeCount==original);
        Arm(panel);
        for(NSDictionary *frame in frames)[panel receive:Frame(panel,frame)];
        panel.validGrant=NO;
        Drain(panel);
        assert(!panel.staged.count && board.changeCount==original);
        panel.validGrant=YES;
        Arm(panel);
        WorkspaceStagedFiles *full=[WorkspaceStagedFiles new];
        full.size=128*1024*1024;
        full.expires=NSProcessInfo.processInfo.systemUptime+5;
        [panel.staged addObject:full];
        for(NSDictionary *frame in frames)[panel receive:Frame(panel,frame)];
        assert(panel.result==-1 && board.changeCount==original);
        [panel.staged removeAllObjects];
        Arm(panel);
        for(NSDictionary *frame in frames)[panel receive:Frame(panel,frame)];
        [board clearContents];
        assert([board setString:@"newer" forType:NSPasteboardTypeString]);
        Drain(panel);
        assert(!panel.staged.count && [[board stringForType:NSPasteboardTypeString]isEqual:@"newer"]);
        panel.change=board.changeCount;
        if(argc==2){
            NSData *json=[NSData dataWithContentsOfFile:[NSString stringWithUTF8String:argv[1]]];
            frames=[NSJSONSerialization JSONObjectWithData:json options:0 error:NULL];
            assert([frames isKindOfClass:NSArray.class] && frames.count>=3);
        }
        Arm(panel);
        for(NSDictionary *frame in frames)[panel receive:Frame(panel,frame)];
        Drain(panel);
        assert(panel.result==1 && panel.staged.count==1 && panel.change==board.changeCount);
        assert([board.types containsObject:NSPasteboardTypeFileURL]);
        NSArray<NSURL*> *urls=[board readObjectsForClasses:@[NSURL.class]
                          options:@{NSPasteboardURLReadingFileURLsOnlyKey:@YES}];
        assert(urls.count==2 && ![urls.firstObject isEqual:urls.lastObject]);
        for(NSURL *url in urls){
            struct stat s;
            assert([url.lastPathComponent isEqual:@"文 #.txt"] && !lstat(url.fileSystemRepresentation,&s));
            assert(S_ISREG(s.st_mode) && (s.st_mode&0777)==0600);
            id quarantine=nil;
            assert([url getResourceValue:&quarantine forKey:NSURLQuarantinePropertiesKey error:NULL]);
            assert([quarantine isKindOfClass:NSDictionary.class]);
        }
        assert([[NSData dataWithContentsOfURL:urls.firstObject] isEqual:[@"hello" dataUsingEncoding:NSUTF8StringEncoding]]);
        assert(![NSData dataWithContentsOfURL:urls.lastObject].length);
        NSInteger published=board.changeCount;
        [panel receive:Frame(panel,frames.lastObject)];
        assert(board.changeCount==published);
        panel.staged.firstObject.expires=0;[panel tick];
        assert(!panel.staged.count && ![NSFileManager.defaultManager fileExistsAtPath:urls.firstObject.path]);
        [board releaseGlobally];
        puts("Private Mac file pasteboard, stale copy, digest, revocation, quota and cleanup passed");
    }
}
