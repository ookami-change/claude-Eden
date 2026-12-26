// Named, disposable fixtures only. No VM, general pasteboard, live policy or UI.
#define main WorkspaceApplicationMain
#import "../src/macos/main.m"
#undef main
#include <assert.h>

@interface PasteFixture: WorkspacePanel
@end
@implementation PasteFixture
- (BOOL)valid {return YES;}
@end

int main(void) {
    @autoreleasepool {
        NSURL *folder=[NSURL fileURLWithPath:[NSTemporaryDirectory() stringByAppendingPathComponent:NSUUID.UUID.UUIDString]];
        NSFileManager *fm=NSFileManager.defaultManager;
        assert([fm createDirectoryAtURL:folder withIntermediateDirectories:NO attributes:nil error:NULL]);
        rootPath=folder.path;
        NSURL *first=[folder URLByAppendingPathComponent:@"文 #.txt"];
        NSURL *second=[folder URLByAppendingPathComponent:@"file.bin"];
        NSData *bytes=[NSMutableData dataWithLength:AttachmentChunk+8];
        assert([bytes writeToURL:first atomically:YES] && [bytes writeToURL:second atomically:YES]);
        assert(!ReadAttachment(first,8) && !ReadAttachment(folder,AttachmentLimit));
        NSURL *link=[folder URLByAppendingPathComponent:@"link"];
        assert([fm createSymbolicLinkAtURL:link withDestinationURL:first error:NULL]);
        assert(!ReadAttachment(link,AttachmentLimit));
        WorkspacePaste *paste=[WorkspacePaste new];
        paste.identifier=NSUUID.UUID.UUIDString;paste.ticket=NSUUID.UUID.UUIDString;
        assert(([paste prepareFiles:@[first,second] image:nil]));
        NSDictionary *frame=[paste nextFrame];
        assert([frame[@"step"]isEqual:@"begin"] && [frame[@"items"]count]==2);
        assert([frame[@"items"][0][@"name"]isEqual:first.lastPathComponent]);
        assert(![frame.description containsString:folder.path]);
        for(NSUInteger i=0;i<3;i++){
            frame=[paste nextFrame];
            assert([frame[@"offset"]unsignedIntegerValue]==i*AttachmentChunk);
            NSData *part=[[NSData alloc]initWithBase64EncodedString:frame[@"data"] options:0];
            assert(part.length==(i==2?16:AttachmentChunk));
        }
        assert([[[paste nextFrame]objectForKey:@"step"]isEqual:@"end"]);
        assert(paste.sent && !paste.data && ![paste nextFrame]);
        PasteFixture *controls=[PasteFixture new];
        controls.mode=@"both";controls.session=paste.ticket;
        controls.readyUntil=paste.deadline=NSProcessInfo.processInfo.systemUptime+5;
        __block NSInteger result=0;
        __block BOOL focused=YES;
        paste.current=^BOOL{return focused;};
        paste.completion=^(BOOL ok){result+=ok?1:-1;};
        controls.paste=paste;
        NSDictionary *ack=@{@"v":@2,@"id":paste.ticket,@"paste":paste.identifier,@"staged":@YES};
        [controls receive:@{@"v":@2,@"id":paste.ticket,@"paste":@"stale",@"staged":@YES}];
        assert(result==0);
        [controls receive:ack];[controls receive:ack];assert(result==1);
        focused=NO;controls.paste=paste;[controls receive:ack];assert(result==0);
        focused=YES;controls.mode=@"in";controls.paste=paste;[controls receive:ack];assert(result==-1);
        assert([fm removeItemAtURL:folder error:NULL]);
        puts("Attachment framing, single-use ack, revocation and focus checks passed");
    }
}
